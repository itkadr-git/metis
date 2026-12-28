import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCursorOnboard } from "@/features/provider-accounts/hooks/use-provider-accounts";
import type { CursorAccountOnboardResponse } from "@/features/provider-accounts/schemas";
import { ApiError } from "@/lib/api-client";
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
        : "providerAccounts.onboardDialog.cursor.successReimported")}</p>
      {result.account.email && <p className="break-words">{result.account.email}</p>}
      <p>{t("providerAccounts.onboardDialog.cursor.modelAccess")}</p>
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

type CursorOnboardFormProps = {
  onBusyChange: (busy: boolean) => void;
  onDone?: () => void;
};

export function CursorOnboardForm({ onBusyChange, onDone }: CursorOnboardFormProps) {
  const { t } = useTranslation();
  const [apiKey, setApiKey] = useState("");
  const [result, setResult] = useState<CursorAccountOnboardResponse>();
  const { cursorOnboardMutation, onboardCursor } = useCursorOnboard();
  const { error, isPending } = cursorOnboardMutation;
  const code = error instanceof ApiError ? error.code : null;
  const errorKey = code === "cursor_user_identity_required"
    ? "providerAccounts.onboardDialog.cursor.identityRequired"
    : code === "cursor_identity_conflict"
      ? "providerAccounts.onboardDialog.cursor.identityConflict"
      : "providerAccounts.toasts.onboardFailed";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isPending || !apiKey.trim()) return;
    onBusyChange(true);
    try {
      setResult(await onboardCursor({ apiKey: apiKey.trim() }));
      setApiKey("");
    } catch {
      // Keep the masked key for retry and display only a known error code.
    } finally {
      onBusyChange(false);
    }
  }

  if (result) {
    return (
      <div className="space-y-4">
        <CursorSummary result={result} />
        <Button type="button" onClick={onDone ?? (() => setResult(undefined))}>
          {t(onDone ? "common.actions.done" : "providerAccounts.onboardDialog.submit")}
        </Button>
      </div>
    );
  }

  return (
    <form className="space-y-4" aria-busy={isPending} onSubmit={submit}>
      <p className="text-sm text-muted-foreground">
        {t("providerAccounts.onboardDialog.cursor.apiKeyHint")}{" "}
        <a className="underline" href="https://cursor.com/docs/sdk/typescript#authentication" target="_blank" rel="noopener noreferrer">
          {t("providerAccounts.onboardDialog.cursor.docs")}
        </a>
      </p>
      <div className="space-y-2">
        <Label htmlFor="provider-account-api-key">{t("providerAccounts.onboardDialog.cursor.apiKey")}</Label>
        <Input
          id="provider-account-api-key"
          type="password"
          value={apiKey}
          onChange={(event) => setApiKey(event.currentTarget.value)}
          disabled={isPending}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
        />
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{t(errorKey)}</p>}
      <Button type="submit" disabled={isPending || !apiKey.trim()}>
        {t("providerAccounts.onboardDialog.submit")}
      </Button>
    </form>
  );
}
