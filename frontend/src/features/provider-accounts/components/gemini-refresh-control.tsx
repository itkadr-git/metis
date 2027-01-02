import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { geminiError, refreshGeminiInventory } from "@/features/provider-accounts/gemini-browser-api";
import { invalidateProviderAccounts } from "@/features/provider-accounts/hooks/use-provider-accounts";

type Result = { total: number } | { error: string };

type Props = { accountKey: string; refreshRef: string; projectDenied: boolean };

export function GeminiRefreshControl({ accountKey, refreshRef, projectDenied }: Props) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();

  async function check() {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setResult(undefined);
    let outcome: Result;
    try {
      outcome = { total: await refreshGeminiInventory(accountKey, refreshRef) };
    } catch (error) {
      outcome = { error: geminiError(error, "refresh") };
    }
    try {
      await invalidateProviderAccounts(client);
      setResult(outcome);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="space-y-1" aria-live="polite">
      <Button type="button" size="sm" variant="outline" disabled={busy}
        className="h-auto min-h-9 max-w-full whitespace-normal" onClick={() => void check()}>
        {t(busy ? "providerAccounts.geminiRefresh.busy" : "providerAccounts.geminiRefresh.action")}
      </Button>
      {result && "error" in result && !(projectDenied && result.error === "providerAccounts.gemini.projectDenied") && (
        <p className="text-amber-800 dark:text-amber-300">{t(result.error)}</p>
      )}
      {result && "total" in result && (
        <p>{result.total ? t("providerAccounts.geminiRefresh.checked", { total: result.total })
          : t("providerAccounts.geminiRefresh.empty")}</p>
      )}
    </div>
  );
}
