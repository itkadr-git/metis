import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import {
  pollGrokDeviceAuth,
  startGrokDeviceAuth,
} from "@/features/provider-accounts/api";
import {
  invalidateProviderModelQueries,
  invalidateProviderAccounts,
} from "@/features/provider-accounts/hooks/use-provider-accounts";
import type {
  GrokDeviceFlowStatus,
  GrokDeviceStartResponse,
  GrokDeviceStatusResponse,
} from "@/features/provider-accounts/schemas";

export type GrokDeviceAuthState = {
  status: GrokDeviceFlowStatus | "idle" | "starting";
  /** Opaque server-side handle. Never rendered, never logged. */
  flowId: string | null;
  verificationUrl: string | null;
  userCode: string | null;
  intervalSeconds: number | null;
  expiresInSeconds: number | null;
  errorMessage: string | null;
};

const IDLE_STATE: GrokDeviceAuthState = {
  status: "idle",
  flowId: null,
  verificationUrl: null,
  userCode: null,
  intervalSeconds: null,
  expiresInSeconds: null,
  errorMessage: null,
};

type UseGrokDeviceAuthOptions = {
  /** Runs once the flow succeeds, after the list refresh is queued. */
  onSuccess?: (setupAccountKey: string | null) => void;
};

export function useGrokDeviceAuth({ onSuccess }: UseGrokDeviceAuthOptions = {}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [state, setState] = useState<GrokDeviceAuthState>(IDLE_STATE);
  const stateRef = useRef<GrokDeviceAuthState>(IDLE_STATE);
  // One generation per started flow: a late poll of a reset or replaced flow
  // is dropped instead of overwriting the state a newer flow owns.
  const generationRef = useRef(0);
  const pollTimerRef = useRef<number | null>(null);
  const countdownTimerRef = useRef<number | null>(null);
  const onSuccessRef = useRef(onSuccess);
  const pollRef = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    onSuccessRef.current = onSuccess;
  }, [onSuccess]);

  const setGrokState = useCallback(
    (updater: GrokDeviceAuthState | ((current: GrokDeviceAuthState) => GrokDeviceAuthState)) => {
      setState((current) => {
        const next = typeof updater === "function" ? updater(current) : updater;
        stateRef.current = next;
        return next;
      });
    },
    [],
  );

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const clearCountdownTimer = useCallback(() => {
    if (countdownTimerRef.current !== null) {
      window.clearInterval(countdownTimerRef.current);
      countdownTimerRef.current = null;
    }
  }, []);

  const reset = useCallback(() => {
    generationRef.current += 1;
    clearPollTimer();
    clearCountdownTimer();
    setGrokState(IDLE_STATE);
  }, [clearCountdownTimer, clearPollTimer, setGrokState]);

  const schedulePollTimer = useCallback(
    (intervalSeconds: number | null) => {
      clearPollTimer();
      if (!intervalSeconds || intervalSeconds <= 0) {
        return;
      }
      pollTimerRef.current = window.setTimeout(() => {
        pollTimerRef.current = null;
        void pollRef.current();
      }, intervalSeconds * 1000);
    },
    [clearPollTimer],
  );

  const scheduleCountdownTimer = useCallback(
    (expiresInSeconds: number | null) => {
      clearCountdownTimer();
      if (!expiresInSeconds || expiresInSeconds <= 0) {
        return;
      }
      countdownTimerRef.current = window.setInterval(() => {
        setGrokState((prev) => {
          const next = Math.max(0, (prev.expiresInSeconds ?? 0) - 1);
          if (next === 0 && countdownTimerRef.current !== null) {
            // The backend stays the source of truth: it answers `expired` on
            // the next poll, so only the ticking stops here.
            window.clearInterval(countdownTimerRef.current);
            countdownTimerRef.current = null;
          }
          return { ...prev, expiresInSeconds: next };
        });
      }, 1000);
    },
    [clearCountdownTimer, setGrokState],
  );

  const finishTerminal = useCallback(
    (status: Extract<GrokDeviceFlowStatus, "expired" | "denied" | "error">, message: string | null) => {
      clearPollTimer();
      clearCountdownTimer();
      setGrokState((prev) => ({
        ...prev,
        status,
        errorMessage: message ?? t(`providerAccounts.grokDevice.errors.${status}`),
      }));
    },
    [clearCountdownTimer, clearPollTimer, setGrokState, t],
  );

  const poll = useCallback(async () => {
    const generation = generationRef.current;
    const flowId = stateRef.current.flowId;
    if (!flowId) {
      return;
    }
    const isCurrent = () => generationRef.current === generation && stateRef.current.flowId === flowId;

    let outcome: GrokDeviceStatusResponse;
    try {
      outcome = await pollGrokDeviceAuth(flowId);
    } catch (error) {
      if (!isCurrent()) {
        return;
      }
      // The backend's safe envelope message (unknown flow, upstream refusal)
      // or a plain transport note. The flow stops and the operator starts a
      // fresh one; no flow id or provider detail is echoed.
      const message = error instanceof Error && error.message ? error.message : null;
      finishTerminal("error", message ?? t("providerAccounts.grokDevice.errors.error"));
      return;
    }

    if (!isCurrent()) {
      return;
    }

    if (outcome.status === "success") {
      clearPollTimer();
      clearCountdownTimer();
      setGrokState({ ...IDLE_STATE, status: "success" });
      const setupAccountKey = outcome.account?.provider === "grok" && outcome.sourceSetup
        ? outcome.account.accountKey : null;
      if (!setupAccountKey || !onSuccessRef.current) {
        toast.success(
          outcome.created === false
            ? t("providerAccounts.toasts.reimported")
            : t("providerAccounts.toasts.onboarded"),
        );
        const status = outcome.sourceSetup?.status;
        if (status && status !== "configured" && status !== "syncing") {
          toast.warning(t(`providerAccounts.grokSetup.status.${status}`));
        }
      }
      if (outcome.sourceSetup) invalidateProviderModelQueries(queryClient);
      void invalidateProviderAccounts(queryClient);
      onSuccessRef.current?.(setupAccountKey);
      return;
    }

    if (outcome.status === "pending") {
      // slow_down and drift arrive as the server's updated interval hint.
      if (outcome.intervalSeconds != null) {
        schedulePollTimer(outcome.intervalSeconds);
      }
      if (outcome.expiresInSeconds != null) {
        setGrokState((prev) => ({ ...prev, expiresInSeconds: outcome.expiresInSeconds ?? prev.expiresInSeconds }));
      }
      return;
    }

    finishTerminal(outcome.status, outcome.errorMessage ?? null);
  }, [clearCountdownTimer, clearPollTimer, finishTerminal, queryClient, schedulePollTimer, setGrokState, t]);

  useEffect(() => {
    pollRef.current = poll;
  }, [poll]);

  const start = useCallback(async () => {
    generationRef.current += 1;
    const generation = generationRef.current;
    const isCurrent = () => generationRef.current === generation;
    clearPollTimer();
    clearCountdownTimer();
    setGrokState({ ...IDLE_STATE, status: "starting" });

    let offer: GrokDeviceStartResponse;
    try {
      offer = await startGrokDeviceAuth();
    } catch (error) {
      if (!isCurrent()) {
        return;
      }
      clearPollTimer();
      clearCountdownTimer();
      const message = error instanceof Error && error.message ? error.message : null;
      setGrokState({
        ...IDLE_STATE,
        status: "error",
        errorMessage: message ?? t("providerAccounts.grokDevice.errors.startFailed"),
      });
      return;
    }

    if (!isCurrent()) {
      return;
    }

    setGrokState({
      status: "pending",
      flowId: offer.flowId,
      verificationUrl: offer.verificationUrl,
      userCode: offer.userCode,
      intervalSeconds: offer.intervalSeconds,
      expiresInSeconds: offer.expiresInSeconds,
      errorMessage: null,
    });
    schedulePollTimer(offer.intervalSeconds);
    scheduleCountdownTimer(offer.expiresInSeconds);
  }, [clearCountdownTimer, clearPollTimer, scheduleCountdownTimer, schedulePollTimer, setGrokState, t]);

  useEffect(() => {
    return () => {
      generationRef.current += 1;
      clearPollTimer();
      clearCountdownTimer();
    };
  }, [clearCountdownTimer, clearPollTimer]);

  return {
    state,
    start,
    reset,
  };
}
