import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import {
  pollCopilotDeviceAuth,
  startCopilotDeviceAuth,
} from "@/features/provider-accounts/api";
import type {
  CopilotDeviceFlowStatus,
  CopilotDeviceStartResponse,
  CopilotDeviceStatusResponse,
  ProviderAccount,
} from "@/features/provider-accounts/schemas";

export type CopilotDeviceAuthState = {
  status: CopilotDeviceFlowStatus | "idle" | "starting";
  /** Opaque server-side handle. Never rendered, never logged. */
  flowId: string | null;
  verificationUrl: string | null;
  userCode: string | null;
  intervalSeconds: number | null;
  expiresInSeconds: number | null;
  /** Safe retryable transport note while the flow stays pending. */
  errorMessage: string | null;
  account: ProviderAccount | null;
  created: boolean | null;
  sessionExpiresAt: string | null;
  sessionRefreshInSeconds: number | null;
};

const IDLE_STATE: CopilotDeviceAuthState = {
  status: "idle",
  flowId: null,
  verificationUrl: null,
  userCode: null,
  intervalSeconds: null,
  expiresInSeconds: null,
  errorMessage: null,
  account: null,
  created: null,
  sessionExpiresAt: null,
  sessionRefreshInSeconds: null,
};

type UseCopilotDeviceAuthOptions = {
  /** Runs once the flow succeeds, after the list refresh is queued. */
  onSuccess?: () => void;
};

export function useCopilotDeviceAuth({ onSuccess }: UseCopilotDeviceAuthOptions = {}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [state, setState] = useState<CopilotDeviceAuthState>(IDLE_STATE);
  const stateRef = useRef<CopilotDeviceAuthState>(IDLE_STATE);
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

  const setCopilotState = useCallback(
    (updater: CopilotDeviceAuthState | ((current: CopilotDeviceAuthState) => CopilotDeviceAuthState)) => {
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
    setCopilotState(IDLE_STATE);
  }, [clearCountdownTimer, clearPollTimer, setCopilotState]);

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
        setCopilotState((prev) => {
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
    [clearCountdownTimer, setCopilotState],
  );

  const finishTerminal = useCallback(
    (status: Extract<CopilotDeviceFlowStatus, "expired" | "denied" | "error">, message: string | null) => {
      clearPollTimer();
      clearCountdownTimer();
      setCopilotState((prev) => ({
        ...prev,
        status,
        errorMessage: message ?? t(`providerAccounts.copilotDevice.errors.${status}`),
      }));
    },
    [clearCountdownTimer, clearPollTimer, setCopilotState, t],
  );

  const poll = useCallback(async () => {
    const generation = generationRef.current;
    const flowId = stateRef.current.flowId;
    if (!flowId) {
      return;
    }
    const isCurrent = () => generationRef.current === generation && stateRef.current.flowId === flowId;

    let outcome: CopilotDeviceStatusResponse;
    try {
      outcome = await pollCopilotDeviceAuth(flowId);
    } catch (error) {
      if (!isCurrent()) {
        return;
      }
      // The backend's safe envelope message (unknown flow, upstream refusal)
      // or a plain transport note. The flow stops and the operator starts a
      // fresh one; no flow id or provider detail is echoed.
      const message = error instanceof Error && error.message ? error.message : null;
      finishTerminal("error", message ?? t("providerAccounts.copilotDevice.errors.error"));
      return;
    }

    if (!isCurrent()) {
      return;
    }

    if (outcome.status === "success") {
      clearPollTimer();
      clearCountdownTimer();
      setCopilotState((prev) => ({
        ...prev,
        status: "success",
        errorMessage: null,
        account: outcome.account ?? prev.account,
        created: outcome.created ?? prev.created,
        sessionExpiresAt: outcome.sessionExpiresAt ?? prev.sessionExpiresAt,
        sessionRefreshInSeconds: outcome.sessionRefreshInSeconds ?? prev.sessionRefreshInSeconds,
      }));
      toast.success(
        outcome.created === false
          ? t("providerAccounts.toasts.reimported")
          : t("providerAccounts.toasts.onboarded"),
      );
      void queryClient.invalidateQueries({ queryKey: ["provider-accounts"] });
      onSuccessRef.current?.();
      return;
    }

    if (outcome.status === "pending") {
      // slow_down, drift and the retryable transport note arrive as the
      // server's updated interval hint; the flow keeps polling either way.
      if (outcome.intervalSeconds != null) {
        schedulePollTimer(outcome.intervalSeconds);
      }
      setCopilotState((prev) => ({
        ...prev,
        errorMessage: outcome.errorMessage ?? null,
        expiresInSeconds: outcome.expiresInSeconds ?? prev.expiresInSeconds,
      }));
      return;
    }

    finishTerminal(outcome.status, outcome.errorMessage ?? null);
  }, [clearCountdownTimer, clearPollTimer, finishTerminal, queryClient, schedulePollTimer, setCopilotState, t]);

  useEffect(() => {
    pollRef.current = poll;
  }, [poll]);

  const start = useCallback(
    async (accountKey: string) => {
      generationRef.current += 1;
      const generation = generationRef.current;
      const isCurrent = () => generationRef.current === generation;
      clearPollTimer();
      clearCountdownTimer();
      setCopilotState({ ...IDLE_STATE, status: "starting" });

      let offer: CopilotDeviceStartResponse;
      try {
        offer = await startCopilotDeviceAuth(accountKey);
      } catch (error) {
        if (!isCurrent()) {
          return;
        }
        clearPollTimer();
        clearCountdownTimer();
        const message = error instanceof Error && error.message ? error.message : null;
        setCopilotState({
          ...IDLE_STATE,
          status: "error",
          errorMessage: message ?? t("providerAccounts.copilotDevice.errors.startFailed"),
        });
        return;
      }

      if (!isCurrent()) {
        return;
      }

      setCopilotState({
        ...IDLE_STATE,
        status: "pending",
        flowId: offer.flowId,
        verificationUrl: offer.verificationUrl,
        userCode: offer.userCode,
        intervalSeconds: offer.intervalSeconds,
        expiresInSeconds: offer.expiresInSeconds,
      });
      schedulePollTimer(offer.intervalSeconds);
      scheduleCountdownTimer(offer.expiresInSeconds);
    },
    [clearCountdownTimer, clearPollTimer, scheduleCountdownTimer, schedulePollTimer, setCopilotState, t],
  );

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
