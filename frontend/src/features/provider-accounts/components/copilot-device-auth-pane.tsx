import { CircleAlert, ExternalLink, Loader2 } from "lucide-react";
import { useRef } from "react";
import { useTranslation } from "react-i18next";

import { CopyButton } from "@/components/copy-button";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import type { CopilotDeviceAuthState } from "@/features/provider-accounts/hooks/use-copilot-device-auth";
import { formatCountdown, formatDateTimeInline } from "@/utils/formatters";

type CopilotDeviceAuthPaneProps = {
  state: CopilotDeviceAuthState;
  /** The shared account-key field's current value; the flow starts against it. */
  accountKey: string;
  busy: boolean;
  onStart: (accountKey: string) => void;
  onDismiss: () => void;
};

/**
 * The Copilot branch of the add-provider dialog: the whole RFC 8628 device
 * flow in one pane. It renders the operator-facing offer only -- verification
 * URL, user code, remaining lifetime -- and the safe outcomes. No token,
 * device code, session token or flow id has a field here.
 */
export function CopilotDeviceAuthPane({ state, accountKey, busy, onStart, onDismiss }: CopilotDeviceAuthPaneProps) {
  const { t } = useTranslation();
  const terminal = state.status === "expired" || state.status === "denied" || state.status === "error";
  const safeError =
    state.errorMessage ?? (terminal ? t(`providerAccounts.copilotDevice.errors.${state.status}`) : null);
  const trimmedKey = accountKey.trim();
  const accountKeyLabel = state.account?.accountKey ?? "";
  const rootRef = useRef<HTMLDivElement>(null);

  // The clicked Start/retry button unmounts when the flow moves on; focus
  // must land on this pane instead of the body, or the dialog's outside-focus
  // dismissal would close it and kill a just-started flow.
  const startFlow = () => {
    rootRef.current?.focus({ preventScroll: true });
    onStart(trimmedKey);
  };

  return (
    <div ref={rootRef} tabIndex={-1} className="space-y-4 focus:outline-none">
      {state.status === "idle" ? (
        <>
          <p className="text-xs text-muted-foreground">
            {t("providerAccounts.onboardDialog.copilot.deviceHint")}
          </p>
          <DialogFooter>
            <Button type="button" variant="outline" className="cursor-pointer" onClick={onDismiss}>
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              data-testid="copilot-device-start"
              className="cursor-pointer disabled:cursor-not-allowed"
              disabled={busy || trimmedKey.length === 0}
              onClick={startFlow}
            >
              {t("providerAccounts.onboardDialog.copilot.start")}
            </Button>
          </DialogFooter>
        </>
      ) : state.status === "starting" ? (
        <>
          <div
            data-testid="copilot-device-starting"
            className="flex items-center gap-2 text-sm text-muted-foreground"
          >
            <Loader2 className="h-4 w-4 animate-spin" />
            <span>{t("providerAccounts.copilotDevice.starting")}</span>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" className="cursor-pointer" onClick={onDismiss}>
              {t("common.cancel")}
            </Button>
          </DialogFooter>
        </>
      ) : state.status === "pending" ? (
        <>
          <div className="space-y-3 text-sm">
            <ol className="list-inside list-decimal space-y-1 text-xs text-muted-foreground">
              <li>{t("providerAccounts.copilotDevice.steps.open")}</li>
              <li>{t("providerAccounts.copilotDevice.steps.code")}</li>
              <li>{t("providerAccounts.copilotDevice.steps.confirm")}</li>
            </ol>

            {state.userCode ? (
              <div className="space-y-1.5">
                <p className="text-xs font-medium text-muted-foreground">
                  {t("providerAccounts.copilotDevice.userCode")}
                </p>
                <div className="flex items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2">
                  <p
                    data-testid="copilot-device-user-code"
                    className="min-w-0 flex-1 font-mono text-lg font-bold tracking-widest"
                  >
                    {state.userCode}
                  </p>
                  <CopyButton value={state.userCode} iconOnly />
                </div>
              </div>
            ) : null}

            {state.verificationUrl ? (
              <div className="space-y-1.5">
                <p className="text-xs font-medium text-muted-foreground">
                  {t("providerAccounts.copilotDevice.verificationUrl")}
                </p>
                <div className="flex min-w-0 items-center gap-2 overflow-hidden rounded-lg border bg-muted/20 px-3 py-2">
                  <p
                    data-testid="copilot-device-verification-url"
                    className="min-w-0 flex-1 truncate break-all font-mono text-xs"
                  >
                    {state.verificationUrl}
                  </p>
                  <CopyButton value={state.verificationUrl} iconOnly />
                </div>
              </div>
            ) : null}

            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span>
                {t("providerAccounts.copilotDevice.waiting")}
                {state.expiresInSeconds != null && state.expiresInSeconds > 0
                  ? ` · ${t("providerAccounts.copilotDevice.expiresIn", {
                      time: formatCountdown(state.expiresInSeconds),
                    })}`
                  : "..."}
              </span>
            </div>

            {state.errorMessage ? (
              <p
                data-testid="copilot-device-transport-hint"
                className="rounded-md border bg-muted/30 px-2 py-1 text-xs text-muted-foreground"
              >
                {state.errorMessage}
              </p>
            ) : null}
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" className="cursor-pointer" onClick={onDismiss}>
              {t("common.cancel")}
            </Button>
            {state.verificationUrl ? (
              <Button type="button" className="cursor-pointer disabled:cursor-not-allowed" asChild>
                <a href={state.verificationUrl} target="_blank" rel="noreferrer">
                  <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
                  {t("providerAccounts.copilotDevice.openLink")}
                </a>
              </Button>
            ) : null}
          </DialogFooter>
        </>
      ) : state.status === "success" ? (
        <>
          <div className="space-y-3 text-sm">
            <p data-testid="copilot-device-success" className="font-medium">
              {t(
                state.created === false
                  ? "providerAccounts.copilotDevice.successReimported"
                  : "providerAccounts.copilotDevice.successCreated",
                { accountKey: accountKeyLabel },
              )}
            </p>
            <dl className="space-y-1.5 rounded-md border p-3 text-sm">
              {state.sessionExpiresAt ? (
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted-foreground">
                    {t("providerAccounts.copilotDevice.sessionExpiresAt")}
                  </dt>
                  <dd data-testid="copilot-device-session-expires" className="font-mono text-xs">
                    {formatDateTimeInline(state.sessionExpiresAt)}
                  </dd>
                </div>
              ) : null}
              {state.sessionRefreshInSeconds != null ? (
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted-foreground">
                    {t("providerAccounts.copilotDevice.sessionRefreshIn")}
                  </dt>
                  <dd data-testid="copilot-device-session-refresh" className="font-mono text-xs">
                    {formatCountdown(state.sessionRefreshInSeconds)}
                  </dd>
                </div>
              ) : null}
            </dl>
          </div>
          <DialogFooter>
            <Button type="button" data-testid="copilot-device-close" onClick={onDismiss}>
              {t("common.actions.close")}
            </Button>
          </DialogFooter>
        </>
      ) : (
        // Terminal outcomes: expired, denied, error -- each safe and restartable.
        <>
          <div
            data-testid="copilot-device-error"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-3 text-sm text-destructive"
          >
            <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p>{safeError}</p>
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              data-testid="copilot-device-retry"
              className="cursor-pointer disabled:cursor-not-allowed"
              disabled={busy || trimmedKey.length === 0}
              onClick={startFlow}
            >
              {t("providerAccounts.copilotDevice.retry")}
            </Button>
            <Button type="button" className="cursor-pointer disabled:cursor-not-allowed" onClick={onDismiss}>
              {t("common.actions.close")}
            </Button>
          </DialogFooter>
        </>
      )}
    </div>
  );
}
