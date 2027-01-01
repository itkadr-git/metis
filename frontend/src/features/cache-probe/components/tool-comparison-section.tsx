import { useState } from "react";
import { useTranslation } from "react-i18next";

import { AlertMessage } from "@/components/alert-message";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  TOOL_COMPARISON_CHANGES,
  type CacheProbeAccount,
  type CacheProbePlan,
  type ToolComparisonRequest,
  type ToolComparisonRun,
} from "@/features/cache-probe/schemas";
import { formatNumber } from "@/utils/formatters";

type ComparisonPlan = NonNullable<CacheProbePlan["toolComparison"]>;
type Preview = ComparisonPlan & { model: string; account: CacheProbeAccount };

type ToolComparisonSectionProps = {
  plan: ComparisonPlan;
  model: CacheProbePlan["model"];
  account: CacheProbePlan["seedAccount"];
  disabled: boolean;
  running: boolean;
  failed: boolean;
  result?: ToolComparisonRun;
  onRun: (request: ToolComparisonRequest) => void;
};

export function ToolComparisonSection({
  plan, model, account, disabled, running, failed, result, onRun,
}: ToolComparisonSectionProps) {
  const { t, i18n } = useTranslation();
  const [preview, setPreview] = useState<Preview | null>(null);
  const planChanged = !!preview && (
    preview.model !== model || preview.account.accountId !== account?.accountId ||
    preview.account.label !== account?.label || preview.totalCalls !== plan.totalCalls ||
    preview.estimatedTotalInputTokens !== plan.estimatedTotalInputTokens
  );
  const canRun = !disabled && !!model && !!account;
  const cost = (value: ComparisonPlan) => t("cacheProbe.tools.cost", {
    calls: value.totalCalls,
    tokens: formatNumber(value.estimatedTotalInputTokens),
  });
  const selection = (value: Preview) => t("cacheProbe.tools.selection", {
    model: value.model,
    account: value.account.label,
  });
  const percent = new Intl.NumberFormat(i18n.resolvedLanguage, { style: "percent", maximumFractionDigits: 2 });
  const noData = t("cacheProbe.tools.noData");

  return (
    <section className="space-y-2 border-t pt-3" data-testid="cache-tool-comparison">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <h4 className="text-sm font-semibold">{t("cacheProbe.tools.title")}</h4>
          <p className="text-xs text-muted-foreground">{cost(plan)}</p>
          <p className="break-words text-xs text-muted-foreground">
            {model && account ? selection({ ...plan, model, account }) : t("cacheProbe.cost.noAccounts")}
          </p>
        </div>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-8 text-xs"
          data-testid="cache-tool-comparison-run"
          disabled={!canRun}
          onClick={() => {
            if (canRun && model && account) setPreview({ ...plan, model, account });
          }}
        >
          {running ? t("cacheProbe.actions.running") : t("cacheProbe.tools.run")}
        </Button>
      </div>

      {failed ? <AlertMessage variant="error">{t("cacheProbe.tools.failed")}</AlertMessage> : null}
      {result ? (
        <div className="space-y-2" data-testid="cache-tool-comparison-result">
          {result.stoppedReason ? (
            <AlertMessage variant="warning">
              {t(`cacheProbe.tools.stopped.${result.stoppedReason}`)}
            </AlertMessage>
          ) : null}
          <p className="text-xs text-muted-foreground">
            {t("cacheProbe.tools.result", { model: result.model, calls: result.totalCalls })}
          </p>
          <Table className="text-xs">
            <TableHeader>
              <TableRow>
                <TableHead>{t("cacheProbe.tools.series")}</TableHead>
                <TableHead>{t("cacheProbe.tools.ratio")}</TableHead>
                <TableHead>{t("cacheProbe.tools.coverage")}</TableHead>
                <TableHead>{t("cacheProbe.tools.tokens")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {TOOL_COMPARISON_CHANGES.map((change) => {
                const series = result.series.find((item) => item.change === change);
                if (!series) return null;
                const { measured, attempted, inputTokens, cachedTokens, cacheHitRatio } = series;
                const hasTokens = measured > 0 && cachedTokens != null && inputTokens != null;
                return (
                  <TableRow key={change} data-testid={`cache-tool-comparison-${change}`}>
                    <TableHead scope="row">{t(`cacheProbe.tools.change.${change}`)}</TableHead>
                    <TableCell className="tabular-nums">
                      {hasTokens && cacheHitRatio != null ? percent.format(cacheHitRatio) : noData}
                    </TableCell>
                    <TableCell className="tabular-nums">{measured} / {attempted}</TableCell>
                    <TableCell className="tabular-nums">
                      {hasTokens
                        ? `${formatNumber(cachedTokens)} / ${formatNumber(inputTokens)}`
                        : noData}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
          <p className="text-xs text-muted-foreground">
            {t("cacheProbe.tools.sample", { count: plan.comparisonsPerSeries })}
          </p>
        </div>
      ) : null}

      <ConfirmDialog
        open={preview !== null}
        title={t("cacheProbe.tools.confirm")}
        description={preview ? `${cost(preview)} ${selection(preview)} ${t("cacheProbe.tools.quota")}` : undefined}
        confirmLabel={t("cacheProbe.confirm.confirmLabel")}
        confirmDisabled={!canRun || planChanged}
        onOpenChange={(open) => { if (!open) setPreview(null); }}
        onConfirm={() => {
          if (!preview || !canRun || planChanged) return;
          setPreview(null);
          onRun({ confirm: true, expectedAccountId: preview.account.accountId, expectedModel: preview.model });
        }}
      >
        {planChanged ? <AlertMessage variant="warning">{t("cacheProbe.tools.planChanged")}</AlertMessage> : null}
      </ConfirmDialog>
    </section>
  );
}
