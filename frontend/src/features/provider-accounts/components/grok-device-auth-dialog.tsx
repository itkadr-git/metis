import { Check, CircleAlert, Copy, ExternalLink, Loader2 } from "lucide-react";
import { useCallback, useState, type MouseEvent } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { GrokDeviceAuthState } from "@/features/provider-accounts/hooks/use-grok-device-auth";
import { copyToClipboard } from "@/utils/clipboard";
import { formatCountdown } from "@/utils/formatters";

type GrokDeviceAuthDialogProps = {
  open: boolean;
  state: GrokDeviceAuthState;
  onOpenChange: (open: boolean) => void;
  onStart: () => Promise<void> | void;
};

function CopyButton({ text }: { text: string }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(
    async (event: MouseEvent<HTMLButtonElement>) => {
      const trigger = event.currentTarget;
      const dialogContainer = trigger.closest("[role='dialog']");
      const blurAfterCopy = event.detail > 0;

      try {
        const copiedToClipboard = await copyToClipboard(text, {
          container: dialogContainer instanceof HTMLElement ? dialogContainer : undefined,
        });
        if (!copiedToClipboard) {
          toast.error(t("components.copyButton.toasts.failed"));
          return;
        }
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      } catch {
        toast.error(t("components.copyButton.toasts.failed"));
      } finally {
        if (blurAfterCopy) {
          trigger.blur();
        }
      }
    },
    [text, t],
  );

  return (
    <Button
      type="button"
      size="sm"
      variant="ghost"
      className="h-7 cursor-pointer gap-1 px-2 text-xs disabled:cursor-not-allowed"
      onMouseDown={(event) => event.preventDefault()}
      onClick={(event) => void handleCopy(event)}
    >
      {copied ? (
        <>
          <Check className="h-3 w-3" />
          {t("components.copyButton.copiedBang")}
        </>
      ) : (
        <>
          <Copy className="h-3 w-3" />
          {t("components.copyButton.copy")}
        </>
      )}
    </Button>
  );
}

export function GrokDeviceAuthDialog({ open, state, onOpenChange, onStart }: GrokDeviceAuthDialogProps) {
  const { t } = useTranslation();
  const terminal = state.status === "expired" || state.status === "denied" || state.status === "error";
  const safeError =
    state.errorMessage ?? (terminal ? t(`providerAccounts.grokDevice.errors.${state.status}`) : null);
  const waiting = state.status === "starting" || state.status === "pending";

  const close = (nextOpen: boolean) => {
    onOpenChange(nextOpen);
  };

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent data-testid="grok-device-dialog">
        <DialogHeader>
          <DialogTitle>{t("providerAccounts.grokDevice.title")}</DialogTitle>
          {state.status === "idle" ? (
            <DialogDescription>{t("providerAccounts.grokDevice.description")}</DialogDescription>
          ) : null}
        </DialogHeader>

        {state.status === "starting" ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground" data-testid="grok-device-starting">
            <Loader2 className="h-4 w-4 animate-spin" />
            <span>{t("providerAccounts.grokDevice.starting")}</span>
          </div>
        ) : null}

        {state.status === "pending" ? (
          <div className="space-y-3 text-sm">
            <ol className="list-inside list-decimal space-y-1 text-xs text-muted-foreground">
              <li>{t("providerAccounts.grokDevice.steps.open")}</li>
              <li>{t("providerAccounts.grokDevice.steps.code")}</li>
              <li>{t("providerAccounts.grokDevice.steps.confirm")}</li>
            </ol>

            {state.userCode ? (
              <div className="space-y-1.5">
                <p className="text-xs font-medium text-muted-foreground">
                  {t("providerAccounts.grokDevice.userCode")}
                </p>
                <div className="flex items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2">
                  <p data-testid="grok-device-user-code" className="min-w-0 flex-1 font-mono text-lg font-bold tracking-widest">
                    {state.userCode}
                  </p>
                  <CopyButton text={state.userCode} />
                </div>
              </div>
            ) : null}

            {state.verificationUrl ? (
              <div className="space-y-1.5">
                <p className="text-xs font-medium text-muted-foreground">
                  {t("providerAccounts.grokDevice.verificationUrl")}
                </p>
                <div className="flex min-w-0 items-center gap-2 overflow-hidden rounded-lg border bg-muted/20 px-3 py-2">
                  <p
                    data-testid="grok-device-verification-url"
                    className="min-w-0 flex-1 truncate break-all font-mono text-xs"
                  >
                    {state.verificationUrl}
                  </p>
                  <CopyButton text={state.verificationUrl} />
                </div>
              </div>
            ) : null}

            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span>
                {t("providerAccounts.grokDevice.waiting")}
                {state.expiresInSeconds != null && state.expiresInSeconds > 0
                  ? ` · ${t("providerAccounts.grokDevice.expiresIn", {
                      time: formatCountdown(state.expiresInSeconds),
                    })}`
                  : "..."}
              </span>
            </div>
          </div>
        ) : null}

        {terminal ? (
          <div
            data-testid="grok-device-error"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-3 text-sm text-destructive"
          >
            <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p>{safeError}</p>
          </div>
        ) : null}

        <DialogFooter>
          {state.status === "idle" ? (
            <>
              <Button
                type="button"
                variant="outline"
                className="cursor-pointer disabled:cursor-not-allowed"
                onClick={() => close(false)}
              >
                {t("common.cancel")}
              </Button>
              <Button
                type="button"
                data-testid="grok-device-start"
                className="cursor-pointer disabled:cursor-not-allowed"
                onClick={() => void onStart()}
              >
                {t("providerAccounts.grokDevice.start")}
              </Button>
            </>
          ) : null}

          {waiting ? (
            <>
              <Button
                type="button"
                variant="outline"
                className="cursor-pointer disabled:cursor-not-allowed"
                onClick={() => close(false)}
              >
                {t("common.cancel")}
              </Button>
              {state.verificationUrl ? (
                <Button
                  type="button"
                  className="cursor-pointer disabled:cursor-not-allowed"
                  asChild
                >
                  <a href={state.verificationUrl} target="_blank" rel="noreferrer">
                    <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
                    {t("providerAccounts.grokDevice.openLink")}
                  </a>
                </Button>
              ) : null}
            </>
          ) : null}

          {terminal ? (
            <>
              <Button
                type="button"
                variant="outline"
                data-testid="grok-device-retry"
                className="cursor-pointer disabled:cursor-not-allowed"
                onClick={() => void onStart()}
              >
                {t("providerAccounts.grokDevice.retry")}
              </Button>
              <Button
                type="button"
                className="cursor-pointer disabled:cursor-not-allowed"
                onClick={() => close(false)}
              >
                {t("common.actions.close")}
              </Button>
            </>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
