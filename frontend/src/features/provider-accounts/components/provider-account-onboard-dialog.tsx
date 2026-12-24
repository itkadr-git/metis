import { useState } from "react";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  CURSOR_PROVIDER_KEY,
  GROK_PROVIDER_KEY,
  PROVIDER_ACCOUNT_PROVIDERS,
  type CursorAccountOnboardRequest,
  type CursorAccountOnboardResponse,
  type ProviderAccountOnboardRequest,
} from "@/features/provider-accounts/schemas";
import { formatCurrency, formatDateTimeInline, formatPercentNullable } from "@/utils/formatters";

function CursorSummary({ result }: { result: CursorAccountOnboardResponse }) {
  const { t } = useTranslation();
  const { billingCycleStartMs, billingCycleEndMs, enabled, planUsage } = result.usage;
  const date = (ms: number | null) => formatDateTimeInline(ms === null ? null : new Date(ms).toISOString());
  const money = (cents: number | null) => formatCurrency(cents === null ? null : cents / 100);
  return (
    <div className="space-y-3 text-sm">
      <p className="break-words">{t(result.created
        ? "providerAccounts.onboardDialog.cursor.successCreated"
        : "providerAccounts.onboardDialog.cursor.successReimported", { accountKey: result.account.accountKey })}</p>
      <h3 className="font-medium">{t("providerAccounts.onboardDialog.cursor.usageTitle")}</h3>
      <dl className="grid grid-cols-2 gap-2">
        <dt>{t("providerAccounts.onboardDialog.cursor.usage.cycle")}</dt>
        <dd>{date(billingCycleStartMs)} – {date(billingCycleEndMs)}</dd>
        <dt>{t("providerAccounts.onboardDialog.cursor.usage.included")}</dt>
        <dd>{money(planUsage.includedSpend)}</dd>
        <dt>{t("providerAccounts.onboardDialog.cursor.usage.remaining")}</dt>
        <dd>{money(planUsage.remaining)}</dd>
        <dt>{t("providerAccounts.onboardDialog.cursor.usage.totalPercent")}</dt>
        <dd>{formatPercentNullable(planUsage.totalPercentUsed, 2)}</dd>
      </dl>
      {enabled !== null && <p>{t(enabled
        ? "providerAccounts.onboardDialog.cursor.usage.enabled"
        : "providerAccounts.onboardDialog.cursor.usage.disabled")}</p>}
    </div>
  );
}

export type ProviderAccountOnboardDialogProps = {
  cursorFailed: boolean;
  cursorResult: CursorAccountOnboardResponse | undefined;
  onOnboardCursor: (payload: CursorAccountOnboardRequest) => Promise<CursorAccountOnboardResponse>;
  onReset: () => void;
  open: boolean;
  busy: boolean;
  error: string | null;
  onOpenChange: (open: boolean) => void;
  onOnboard: (payload: ProviderAccountOnboardRequest) => Promise<unknown>;
};

export function ProviderAccountOnboardDialog({
  open,
  busy,
  error,
  onOpenChange,
  onOnboard,
  onOnboardCursor,
  cursorResult,
  cursorFailed,
  onReset,
}: ProviderAccountOnboardDialogProps) {
  const { t } = useTranslation();
  const [provider, setProvider] = useState<string>(GROK_PROVIDER_KEY);
  const [apiKey, setApiKey] = useState("");
  const isCursor = provider === CURSOR_PROVIDER_KEY;
  const formError = isCursor ? (cursorFailed ? t("providerAccounts.toasts.onboardFailed") : null) : error;
  const [accountKey, setAccountKey] = useState("");
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [refreshToken, setRefreshToken] = useState("");
  const [idToken, setIdToken] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const clearSecrets = () => {
    setApiKey("");
    setAccessToken("");
    setRefreshToken("");
    setIdToken("");
  };

  const resetForm = () => {
    setProvider(GROK_PROVIDER_KEY);
    setAccountKey("");
    setEmail("");
    setDisplayName("");
    clearSecrets();
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (busy || submitting) {
      return;
    }
    if (!nextOpen) {
      resetForm();
      onReset();
    }
    onOpenChange(nextOpen);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || submitting) {
      return;
    }
    setSubmitting(true);
    try {
      if (isCursor) {
        await onOnboardCursor({ accountKey, apiKey });
        clearSecrets();
        return;
      }
      await onOnboard({
        provider: GROK_PROVIDER_KEY,
        accountKey: accountKey.trim(),
        accessToken,
        refreshToken,
        idToken: idToken.trim() || undefined,
        email: email.trim() || undefined,
        displayName: displayName.trim() || undefined,
      });
      resetForm();
      onOpenChange(false);
    } catch {
      // The open dialog keeps masked values for a corrected retry.
    } finally {
      setSubmitting(false);
    }
  };

  const dialogBusy = busy || submitting;
  const canSubmit = accountKey.trim().length > 0 && (isCursor
    ? apiKey.trim().length > 0
    : accessToken.length > 0 && refreshToken.length > 0);

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("providerAccounts.onboardDialog.title")}</DialogTitle>
          <DialogDescription>{t(isCursor
            ? "providerAccounts.onboardDialog.cursor.apiKeyHint"
            : "providerAccounts.onboardDialog.description")}</DialogDescription>
        </DialogHeader>

        {cursorResult ? (
          <>
            <CursorSummary result={cursorResult} />
            <DialogFooter>
              <Button onClick={() => handleOpenChange(false)} disabled={dialogBusy}>
                {t("common.actions.done")}
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form className="space-y-4" aria-busy={dialogBusy} onSubmit={handleSubmit}>
            <div className="space-y-2">
              <Label htmlFor="provider-account-provider">{t("providerAccounts.onboardDialog.provider")}</Label>
              <Select value={provider} disabled={dialogBusy} onValueChange={(value) => {
                clearSecrets();
                onReset();
                setProvider(value);
              }}>
                <SelectTrigger id="provider-account-provider" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PROVIDER_ACCOUNT_PROVIDERS.filter((option) => option.value === GROK_PROVIDER_KEY || option.value === CURSOR_PROVIDER_KEY).map((option) => (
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
                disabled={dialogBusy}
                autoComplete="off"
                placeholder={t("providerAccounts.onboardDialog.accountKeyHint")}
              />
            </div>

            {isCursor ? (
              <div className="space-y-2">
                <Label htmlFor="provider-account-api-key">{t("providerAccounts.onboardDialog.cursor.apiKey")}</Label>
                <Input
                  id="provider-account-api-key"
                  type="password"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.currentTarget.value)}
                  disabled={dialogBusy}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                />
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

            {formError ? (
              <p className="rounded-md border border-destructive/30 bg-destructive/10 px-2 py-1 text-xs text-destructive">
                {formError}
              </p>
            ) : null}

            <DialogFooter>
              <Button type="submit" disabled={dialogBusy || !canSubmit}>
                {t("providerAccounts.onboardDialog.submit")}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
