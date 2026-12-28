import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { cancelCursorLogin, cursorApprovalLink, pollCursorLogin, startCursorLogin } from "@/features/provider-accounts/cursor-browser-api";
import { invalidateProviderAccounts } from "@/features/provider-accounts/hooks/use-provider-accounts";
import type { CursorAccountOnboardResponse } from "@/features/provider-accounts/schemas";
import { ApiError } from "@/lib/api-client";

type Attempt = {
  flowId?: string;
  timer?: ReturnType<typeof setTimeout>;
  expiry?: ReturnType<typeof setTimeout>;
  controller: AbortController;
};
type State = { status: "idle" | "starting" } | { status: "pending"; link: string } | { status: "failed"; code: string };

function stop(attempt: Attempt, cancel: boolean) {
  clearTimeout(attempt.timer);
  clearTimeout(attempt.expiry);
  attempt.controller.abort();
  if (cancel && attempt.flowId) void cancelCursorLogin(attempt.flowId).catch(() => {});
}

export function useCursorBrowserLogin(onSuccess: (result: CursorAccountOnboardResponse) => void) {
  const active = useRef<Attempt | null>(null);
  const [state, setState] = useState<State>({ status: "idle" });
  const client = useQueryClient();

  useEffect(() => () => {
    const attempt = active.current;
    active.current = null;
    if (attempt) stop(attempt, true);
  }, []);

  function cancel() {
    const attempt = active.current;
    active.current = null;
    if (attempt) stop(attempt, true);
    setState({ status: "idle" });
  }

  async function start() {
    if (active.current) return;
    const attempt: Attempt = { controller: new AbortController() };
    active.current = attempt;
    setState({ status: "starting" });

    const finish = (cancelFlow: boolean) => {
      active.current = null;
      stop(attempt, cancelFlow);
    };
    const fail = (code: string) => {
      if (active.current !== attempt) return;
      finish(code !== "cursor_flow_not_found");
      setState({ status: "failed", code });
    };
    const failRequest = (error: unknown) => fail(error instanceof ApiError ? error.code : "cursor_login_failed");

    try {
      // A late start reply is needed to cancel a flow whose ID was not yet known at teardown.
      const flow = await startCursorLogin();
      attempt.flowId = flow.flowId;
      if (active.current !== attempt) {
        stop(attempt, true);
        return;
      }
      const link = cursorApprovalLink(flow.verificationUrl);
      if (!link) {
        fail("cursor_login_failed");
        return;
      }
      setState({ status: "pending", link });
      const interval = flow.intervalSeconds * 1000;
      const poll = async () => {
        if (active.current !== attempt) return;
        try {
          const response = await pollCursorLogin(flow.flowId, attempt.controller.signal);
          if (active.current !== attempt) return;
          if (response.status === "pending") {
            attempt.timer = setTimeout(poll, interval);
          } else {
            finish(false);
            setState({ status: "idle" });
            void invalidateProviderAccounts(client);
            onSuccess(response.result);
          }
        } catch (error) {
          failRequest(error);
        }
      };
      attempt.timer = setTimeout(poll, interval);
      attempt.expiry = setTimeout(() => {
        if (active.current !== attempt) return;
        finish(true);
        setState({ status: "failed", code: "cursor_flow_not_found" });
      }, Math.min(flow.expiresInSeconds * 1000, 2_147_483_647));
    } catch (error) {
      failRequest(error);
    }
  }

  return { state, start, cancel };
}
