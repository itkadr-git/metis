import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { runGrokProbe } from "@/features/provider-accounts/api";
import type { GrokProbeResponse } from "@/features/provider-accounts/schemas";
import { formatDateTimeInline } from "@/utils/formatters";

import { GrokQuotaDetails } from "./grok-quota-details";

export function GrokProbePanel({
  accountKey,
  apiKeyId,
  models,
  disabled,
}: {
  accountKey: string;
  apiKeyId: string;
  models: string[];
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const [model, setModel] = useState(models[0] ?? "");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState<GrokProbeResponse | null>(null);

  const run = async () => {
    if (!model) return;
    setBusy(true);
    setFailed(false);
    setResult(null);
    try {
      setResult(await runGrokProbe({ accountKey, apiKeyId, model, confirmed: true }));
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2 rounded-md border p-3" data-testid="grok-probe-panel">
      <div className="flex flex-col gap-2 sm:flex-row">
        <select
          aria-label={t("providerAccounts.grokProbe.model")}
          className="h-9 min-w-0 flex-1 rounded-md border bg-background px-2 text-sm"
          value={model}
          disabled={busy || disabled}
          onChange={(event) => { setModel(event.target.value); setResult(null); setFailed(false); }}
        >
          {models.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
        <Button type="button" variant="outline" disabled={busy || disabled || !model} onClick={() => void run()}>
          {t(busy ? "providerAccounts.grokProbe.running" : "providerAccounts.grokProbe.action")}
        </Button>
      </div>
      {failed && <p role="alert" className="text-destructive">{t("providerAccounts.grokProbe.failed")}</p>}
      {result && (
        <div className="space-y-1 text-xs" aria-live="polite" data-testid="grok-probe-result">
          <Badge variant={result.outcome === "success" ? "secondary" : "destructive"}>
            {t(`providerAccounts.grokProbe.outcome.${result.outcome}`)}
          </Badge>
          <p>{t("providerAccounts.grokProbe.completed", { time: formatDateTimeInline(result.completedAt) })}</p>
          {result.actualModel && <p className="break-all font-mono">{result.actualModel}</p>}
          <p className="break-all font-mono">
            {t("providerAccounts.grokProbe.id", { id: result.upstreamResponseId ?? result.probeId })}
          </p>
          {result.billing && <GrokQuotaDetails billing={result.billing} />}
          {result.errorCode && <p className="break-all">{t("providerAccounts.grokProbe.errorCode", { code: result.errorCode })}</p>}
        </div>
      )}
    </div>
  );
}
