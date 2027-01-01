import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  cancelGemini, confirmGeminiSource, geminiError, geminiProjects, geminiSourceFailure, pollGemini,
  previewGeminiSource, startGemini, type GeminiProject, type GeminiRenewal, type GeminiSourceSelection,
} from "@/features/provider-accounts/gemini-browser-api";
import { invalidateProviderAccounts, invalidateProviderModelQueries } from "@/features/provider-accounts/hooks/use-provider-accounts";

export type GeminiSourceState =
  | { phase: "loading" | "review" | "saving" | "prepared" }
  | { phase: "failed"; message: string; retry: boolean };

type State =
  | { status: "loading" | "starting" }
  | { status: "success"; selection: GeminiSourceSelection; source: GeminiSourceState }
  | { status: "reconnected"; model: string }
  | { status: "ready"; projects: GeminiProject[] }
  | { status: "pending"; link: string; label: string; model: string }
  | { status: "failed"; message: string };

type Offer = {
  flowId: string;
  selection: GeminiSourceSelection;
  deadline: number;
  ref?: string;
  busy: boolean;
};

type Attempt = {
  controller: AbortController;
  timer?: ReturnType<typeof setTimeout>;
  expiry?: ReturnType<typeof setTimeout>;
  flowId?: string;
  offer?: Offer;
};

function stop(attempt: Attempt) {
  clearTimeout(attempt.timer);
  clearTimeout(attempt.expiry);
  attempt.controller.abort();
  if (attempt.flowId) cancelGemini(attempt.flowId);
}

export function useGeminiBrowserLogin(renewal?: GeminiRenewal) {
  const client = useQueryClient();
  const current = useRef<Attempt | null>(null);
  const [state, setState] = useState<State>({ status: "loading" });

  const load = useCallback(() => {
    if (current.current) stop(current.current);
    const attempt: Attempt = { controller: new AbortController() };
    current.current = attempt;
    const { signal } = attempt.controller;
    // Only the surviving mount should rotate the server's one-use project references.
    queueMicrotask(async () => {
      if (signal.aborted) return;
      try {
        const projects = await geminiProjects(signal, renewal);
        if (!signal.aborted) setState({ status: "ready", projects });
      } catch (error) {
        if (signal.aborted) return;
        setState({ status: "failed", message: geminiError(error, "projects") });
        if (renewal) void invalidateProviderAccounts(client);
      }
    });
  }, [client, renewal]);

  useEffect(() => {
    load();
    return () => {
      if (current.current) stop(current.current);
      current.current = null;
    };
  }, [load]);

  function reset() {
    setState({ status: "loading" });
    load();
  }

  function showSource(attempt: Attempt, source: GeminiSourceState) {
    const offer = attempt.offer;
    if (!offer || attempt !== current.current) return;
    if (source.phase === "prepared" || (source.phase === "failed" && !source.retry)) {
      clearTimeout(attempt.expiry);
      current.current = null;
      attempt.offer = undefined;
      attempt.controller.abort();
    }
    setState({ status: "success", selection: offer.selection, source });
  }

  function expire(attempt: Attempt) {
    showSource(attempt, { phase: "failed", message: "providerAccounts.gemini.sourceExpired", retry: false });
  }

  async function preview(attempt: Attempt) {
    const offer = attempt.offer;
    if (!offer || current.current !== attempt || offer.busy || offer.ref) return;
    if (Date.now() >= offer.deadline) return expire(attempt);
    offer.busy = true;
    showSource(attempt, { phase: "loading" });
    try {
      const ref = await previewGeminiSource(offer.flowId, offer.selection, attempt.controller.signal);
      if (current.current !== attempt) return;
      if (Date.now() >= offer.deadline) return expire(attempt);
      offer.ref = ref;
      showSource(attempt, { phase: "review" });
    } catch (error) {
      showSource(attempt, { phase: "failed", ...geminiSourceFailure(error, "preview") });
    } finally {
      offer.busy = false;
    }
  }

  function refreshSource() {
    if (current.current) void preview(current.current);
  }

  async function confirmSource() {
    const active = current.current;
    if (!active?.offer?.ref || active.offer.busy) return;
    if (Date.now() >= active.offer.deadline) return expire(active);
    const { ref, ...previous } = active.offer;
    const offer = { ...previous, busy: true };
    const attempt: Attempt = { controller: active.controller, offer };
    current.current = attempt;
    clearTimeout(active.expiry);
    showSource(attempt, { phase: "saving" });
    try {
      await confirmGeminiSource(ref, offer.selection.model, attempt.controller.signal);
      if (current.current !== attempt) return;
      showSource(attempt, { phase: "prepared" });
      invalidateProviderModelQueries(client);
    } catch (error) {
      if (current.current !== attempt) return;
      const failure = geminiSourceFailure(error, "confirm");
      if (failure.retry) {
        const remaining = offer.deadline - Date.now();
        if (remaining <= 0) return expire(attempt);
        attempt.expiry = setTimeout(() => expire(attempt), remaining);
      }
      showSource(attempt, { phase: "failed", ...failure });
    } finally {
      offer.busy = false;
      void invalidateProviderAccounts(client);
    }
  }

  async function begin(choice: GeminiProject, model: string) {
    const attempt = current.current;
    if (state.status !== "ready" || !attempt || !state.projects.includes(choice) || !choice.models.includes(model)) return;
    const { signal } = attempt.controller;
    if (signal.aborted || attempt.expiry) return;
    setState({ status: "starting" });
    function fail(message: string) {
      if (signal.aborted) return;
      stop(attempt!);
      current.current = null;
      setState({ status: "failed", message });
      if (renewal) void invalidateProviderAccounts(client);
    }
    attempt.expiry = setTimeout(() => fail("providerAccounts.gemini.expired"), 600_000);
    try {
      // Even if the operator closes the form, collect the start reply so we can cancel its server-side flow.
      const { flowId, authorizationUrl } = await startGemini(choice.ref, model, !!renewal);
      if (signal.aborted) return cancelGemini(flowId);
      attempt.flowId = flowId;
      setState({ status: "pending", link: authorizationUrl, label: choice.label, model });
      const check = async () => {
        if (signal.aborted) return;
        try {
          const status = await pollGemini(flowId, model, signal, !!renewal);
          if (signal.aborted) return;
          if (status === "pending") {
            attempt.timer = setTimeout(check, 2000);
            return;
          }
          clearTimeout(attempt.expiry);
          attempt.flowId = undefined;
          if (status === "reconnected") {
            current.current = null;
            setState({ status, model });
            invalidateProviderModelQueries(client);
            void invalidateProviderAccounts(client);
            return;
          }
          attempt.offer = {
            flowId, busy: false, deadline: Date.now() + 300_000,
            selection: { label: choice.label, billing: choice.billing, model: `gemini/${model}` },
          };
          attempt.expiry = setTimeout(() => expire(attempt), 300_000);
          void preview(attempt);
          void invalidateProviderAccounts(client);
        } catch (error) {
          const message = geminiError(error, "poll");
          fail(renewal && message === "providerAccounts.gemini.failed" ? "providerAccounts.gemini.reconnectUnknown" : message);
        }
      };
      attempt.timer = setTimeout(check, 2000);
    } catch (error) {
      fail(geminiError(error, "start"));
    }
  }

  return { state, begin, reset, refreshSource, confirmSource };
}
