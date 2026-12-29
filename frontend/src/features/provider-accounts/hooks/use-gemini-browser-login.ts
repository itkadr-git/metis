import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  cancelGemini, geminiError, geminiProjects, pollGemini, startGemini, type GeminiProject,
} from "@/features/provider-accounts/gemini-browser-api";
import { invalidateProviderAccounts } from "@/features/provider-accounts/hooks/use-provider-accounts";

type State =
  | { status: "loading" | "starting" | "success" }
  | { status: "ready"; projects: GeminiProject[] }
  | { status: "pending"; link: string; label: string; model: string }
  | { status: "failed"; message: string };

type Attempt = {
  controller: AbortController;
  timer?: ReturnType<typeof setTimeout>;
  expiry?: ReturnType<typeof setTimeout>;
  flowId?: string;
};

function stop(attempt: Attempt) {
  clearTimeout(attempt.timer);
  clearTimeout(attempt.expiry);
  attempt.controller.abort();
  if (attempt.flowId) cancelGemini(attempt.flowId);
}

export function useGeminiBrowserLogin() {
  const client = useQueryClient();
  const current = useRef<Attempt | null>(null);
  const [state, setState] = useState<State>({ status: "loading" });

  function load() {
    if (current.current) stop(current.current);
    const attempt: Attempt = { controller: new AbortController() };
    current.current = attempt;
    const { signal } = attempt.controller;
    // Only the surviving mount should rotate the server's one-use project references.
    queueMicrotask(async () => {
      if (signal.aborted) return;
      try {
        const projects = await geminiProjects(signal);
        if (!signal.aborted) setState({ status: "ready", projects });
      } catch (error) {
        if (!signal.aborted) setState({ status: "failed", message: geminiError(error, "projects") });
      }
    });
  }

  useEffect(() => {
    load();
    return () => {
      if (current.current) stop(current.current);
      current.current = null;
    };
  }, []);

  function reset() {
    setState({ status: "loading" });
    load();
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
    }
    attempt.expiry = setTimeout(() => fail("providerAccounts.gemini.expired"), 600_000);
    try {
      // Even if the operator closes the form, collect the start reply so we can cancel its server-side flow.
      const { flowId, authorizationUrl } = await startGemini(choice.ref, model);
      if (signal.aborted) return cancelGemini(flowId);
      attempt.flowId = flowId;
      setState({ status: "pending", link: authorizationUrl, label: choice.label, model });
      const check = async () => {
        if (signal.aborted) return;
        try {
          const status = await pollGemini(flowId, model, signal);
          if (signal.aborted) return;
          if (status === "pending") {
            attempt.timer = setTimeout(check, 2000);
            return;
          }
          clearTimeout(attempt.expiry);
          current.current = null;
          setState({ status: "success" });
          void invalidateProviderAccounts(client);
        } catch (error) {
          fail(geminiError(error, "poll"));
        }
      };
      attempt.timer = setTimeout(check, 2000);
    } catch (error) {
      fail(geminiError(error, "start"));
    }
  }

  return { state, begin, reset };
}
