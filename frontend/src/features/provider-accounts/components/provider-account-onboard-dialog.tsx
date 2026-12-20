import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { CopilotDeviceAuthPane } from "./copilot-device-auth-pane";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { formatCurrency, formatDateTimeInline, formatPercentNullable } from "@/utils/formatters";
import { useCopilotDeviceAuth } from "@/features/provider-accounts/hooks/use-copilot-device-auth";
import {
  COPILOT_PROVIDER_KEY,
  CURSOR_PROVIDER_KEY,
  PROVIDER_ACCOUNT_PROVIDERS,
  type CursorAccountOnboardRequest,
  type CursorAccountOnboardResponse,
  type ProviderAccountOnboardRequest,
} from "@/features/provider-accounts/schemas";

export type ProviderAccountOnboardDialogProps = {
  open: boolean;
  busy: boolean;
  error: string | null;
  onOpenChange: (open: boolean) => void;
  onOnboard: (payload: ProviderAccountOnboardRequest) => Promise<unknown>;
  onCursorOnboard: (payload: CursorAccountOnboardRequest) => Promise<CursorAccountOnboardResponse>;
};

/** One safe usage-summary row: a label plus a rendered numeric-safe fact. */
type UsageRow = { testId: string; label: string; value: string };

function formatCents(cents: number | null | undefined): string {
  return cents === null || cents === undefined ? "--" : formatCurrency(cents / 100);
}

function formatCycleBound(ms: number | null | undefined): string {
  return formatDateTimeInline(ms === null || ms === undefined ? null : new Date(ms).toISOString());
}

/**
 * The success view of a Cursor onboarding: lifecycle facts plus the safe
 * usage summary. Every value comes from the numeric-safe response view, so
 * upstream text cannot be rendered here even if the server sent extra fields.
 */
function CursorOnboardSummary({
  result,
  onDismiss,
}: {
  result: CursorAccountOnboardResponse;
  onDismiss: () => void;
}) {
  const { t } = useTranslation();
  const usage = result.usage;
  const rows: UsageRow[] = [
    {
      testId: "cursor-usage-cycle",
      label: t("providerAccounts.onboardDialog.cursor.usage.cycle"),
      value: formatCycleBound(usage.billingCycleStartMs),
    },
    {
      testId: "cursor-usage-included",
      label: t("providerAccounts.onboardDialog.cursor.usage.included"),
      value: formatCents(usage.planUsage.includedSpendCents),
    },
    {
      testId: "cursor-usage-remaining",
      label: t("providerAccounts.onboardDialog.cursor.usage.remaining"),
      value: formatCents(usage.planUsage.remainingCents),
    },
    {
      testId: "cursor-usage-total-percent",
      label: t("providerAccounts.onboardDialog.cursor.usage.totalPercent"),
      value: formatPercentNullable(usage.planUsage.totalPercentUsed),
    },
  ];

  return (
    <div className="space-y-4">
      <p data-testid="cursor-onboard-success" className="text-sm font-medium">
        {t(
          result.created
            ? "providerAccounts.onboardDialog.cursor.successCreated"
            : "providerAccounts.onboardDialog.cursor.successReimported",
          { accountKey: result.account.accountKey },
        )}
      </p>
      <div data-testid="cursor-usage-summary" className="space-y-2">
        <p className="text-sm text-muted-foreground">
          {t("providerAccounts.onboardDialog.cursor.usageTitle")}
        </p>
        <dl className="space-y-1.5 rounded-md border p-3 text-sm">
          {rows.map((row) => (
            <div key={row.testId} className="flex items-center justify-between gap-3">
              <dt className="text-muted-foreground">{row.label}</dt>
              <dd data-testid={row.testId} className="font-mono text-xs">
                {row.value}
              </dd>
            </div>
          ))}
        </dl>
        {usage.enabled === null || usage.enabled === undefined ? null : (
          <p data-testid="cursor-usage-enabled" className="text-xs text-muted-foreground">
            {t(
              usage.enabled
                ? "providerAccounts.onboardDialog.cursor.usage.enabled"
                : "providerAccounts.onboardDialog.cursor.usage.disabled",
            )}
          </p>
        )}
      </div>
      <DialogFooter>
        <Button type="button" data-testid="cursor-usage-close" onClick={onDismiss}>
          {t("common.actions.close")}
        </Button>
      </DialogFooter>
    </div>
  );
}

export function ProviderAccountOnboardDialog({
  open,
  busy,
  error,
  onOpenChange,
  onOnboard,
  onCursorOnboard,
}: ProviderAccountOnboardDialogProps) {
  const { t } = useTranslation();
  const [provider, setProvider] = useState<string>(PROVIDER_ACCOUNT_PROVIDERS[0].value);
  const [accountKey, setAccountKey] = useState("");
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [refreshToken, setRefreshToken] = useState("");
  const [idToken, setIdToken] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [cursorResult, setCursorResult] = useState<CursorAccountOnboardResponse | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const isCursor = provider === CURSOR_PROVIDER_KEY;
  const isCopilot = provider === COPILOT_PROVIDER_KEY;
  const copilotDevice = useCopilotDeviceAuth();
  const resetCopilotFlow = copilotDevice.reset;
  // The device flow owns timers and a live server-side offer: leaving the
  // Copilot branch cancels it instead of polling behind a hidden form.
  useEffect(() => {
    if (!isCopilot) {
      resetCopilotFlow();
    }
  }, [isCopilot, resetCopilotFlow]);
  const copilotFlowActive = isCopilot &&
    (copilotDevice.state.status === "starting" || copilotDevice.state.status === "pending");

  const clearSecrets = () => {
    setAccessToken("");
    setRefreshToken("");
    setIdToken("");
    setApiKey("");
  };

  const resetForm = () => {
    setAccountKey("");
    setEmail("");
    setDisplayName("");
    setCursorResult(null);
    resetCopilotFlow();
    clearSecrets();
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (busy || submitting) {
      return;
    }
    if (!nextOpen) {
      resetForm();
    }
    onOpenChange(nextOpen);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || submitting || isCopilot) {
      // The device-flow branch starts through its own explicit action only.
      return;
    }
    setSubmitting(true);
    try {
      if (isCursor) {
        const result = await onCursorOnboard({ accountKey: accountKey.trim(), apiKey });
        // The secret is dropped the moment it is exchanged; the dialog stays
        // open on the numeric-safe usage summary until the operator closes it.
        setApiKey("");
        setCursorResult(result);
      } else {
        await onOnboard({
          provider,
          accountKey: accountKey.trim(),
          accessToken,
          refreshToken,
          idToken: idToken.trim() || undefined,
          email: email.trim() || undefined,
          displayName: displayName.trim() || undefined,
        });
        resetForm();
        onOpenChange(false);
      }
    } catch {
      // The open dialog keeps masked values for a corrected retry.
    } finally {
      setSubmitting(false);
    }
  };

  const dialogBusy = busy || submitting;
  const canSubmit = isCursor
    ? accountKey.trim().length > 0 && apiKey.length > 0
    : accountKey.trim().length > 0 && accessToken.length > 0 && refreshToken.length > 0;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("providerAccounts.onboardDialog.title")}</DialogTitle>
          <DialogDescription>{t("providerAccounts.onboardDialog.description")}</DialogDescription>
        </DialogHeader>

        {cursorResult ? (
          <CursorOnboardSummary result={cursorResult} onDismiss={() => handleOpenChange(false)} />
        ) : (
          <form className="space-y-4" aria-busy={dialogBusy} onSubmit={handleSubmit}>
            <div className="space-y-2">
              <Label htmlFor="provider-account-provider">{t("providerAccounts.onboardDialog.provider")}</Label>
              <Select value={provider} onValueChange={setProvider} disabled={dialogBusy}>
                <SelectTrigger id="provider-account-provider" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PROVIDER_ACCOUNT_PROVIDERS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {t(option.labelKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <Label htmlFor="provider-account-account-key">{t("providerAccounts.onboardDialog.accountKey")}</Label>
              <Input
                id="provider-account-account-key"
                value={accountKey}
                onChange={(event) => setAccountKey(event.currentTarget.value)}
                disabled={dialogBusy || copilotFlowActive}
                autoComplete="off"
                placeholder={t("providerAccounts.onboardDialog.accountKeyHint")}
              />
            </div>

            {isCopilot ? (
              <CopilotDeviceAuthPane
                state={copilotDevice.state}
                accountKey={accountKey}
                busy={dialogBusy}
                onStart={(key) => void copilotDevice.start(key)}
                onDismiss={() => handleOpenChange(false)}
              />
            ) : isCursor ? (
              <div className="space-y-2">
                <Label htmlFor="provider-account-cursor-api-key">
                  {t("providerAccounts.onboardDialog.cursor.apiKey")}
                </Label>
                <Input
                  id="provider-account-cursor-api-key"
                  type="password"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.currentTarget.value)}
                  disabled={dialogBusy}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                />
                <p className="text-xs text-muted-foreground">
                  {t("providerAccounts.onboardDialog.cursor.apiKeyHint")}
                </p>
              </div>
            ) : (
              <>
                <div className="space-y-2">
                  <Label htmlFor="provider-account-access-token">{t("providerAccounts.onboardDialog.accessToken")}</Label>
                  <Input
                    id="provider-account-access-token"
                    type="password"
                    value={accessToken}
                    onChange={(event) => setAccessToken(event.currentTarget.value)}
                    disabled={dialogBusy}
                    autoComplete="off"
                    autoCapitalize="none"
                    spellCheck={false}
                  />
                </div>

                <div className="space-y-2">
                  <Label htmlFor="provider-account-refresh-token">{t("providerAccounts.onboardDialog.refreshToken")}</Label>
                  <Input
                    id="provider-account-refresh-token"
                    type="password"
                    value={refreshToken}
                    onChange={(event) => setRefreshToken(event.currentTarget.value)}
                    disabled={dialogBusy}
                    autoComplete="off"
                    autoCapitalize="none"
                    spellCheck={false}
                  />
                </div>

                <div className="space-y-2">
                  <Label htmlFor="provider-account-id-token">{t("providerAccounts.onboardDialog.idToken")}</Label>
                  <Input
                    id="provider-account-id-token"
                    type="password"
                    value={idToken}
                    onChange={(event) => setIdToken(event.currentTarget.value)}
                    disabled={dialogBusy}
                    autoComplete="off"
                    autoCapitalize="none"
                    spellCheck={false}
                  />
                </div>

                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="provider-account-email">{t("providerAccounts.onboardDialog.email")}</Label>
                    <Input
                      id="provider-account-email"
                      type="email"
                      value={email}
                      onChange={(event) => setEmail(event.currentTarget.value)}
                      disabled={dialogBusy}
                      autoComplete="off"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="provider-account-display-name">{t("providerAccounts.onboardDialog.displayName")}</Label>
                    <Input
                      id="provider-account-display-name"
                      value={displayName}
                      onChange={(event) => setDisplayName(event.currentTarget.value)}
                      disabled={dialogBusy}
                      autoComplete="off"
                    />
                  </div>
                </div>
              </>
            )}

            {error ? (
              <p className="rounded-md border border-destructive/30 bg-destructive/10 px-2 py-1 text-xs text-destructive">
                {error}
              </p>
            ) : null}

            {!isCopilot ? (
              <DialogFooter>
                <Button type="submit" disabled={dialogBusy || !canSubmit}>
                  {t("providerAccounts.onboardDialog.submit")}
                </Button>
              </DialogFooter>
            ) : null}
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
