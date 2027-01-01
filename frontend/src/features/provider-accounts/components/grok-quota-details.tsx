import { useTranslation } from "react-i18next";
import { z } from "zod";

import type { GrokQuotaObservation } from "@/features/provider-accounts/schemas";
import { cn } from "@/lib/utils";
import { formatDateTimeInline } from "@/utils/formatters";

const day = z.iso.date();
const instant = z.iso.datetime({ offset: true });

function periodEnd(value: string | null) {
  if (!value) return null;
  if (day.safeParse(value).success) return value;
  return instant.safeParse(value).success && Number.isFinite(Date.parse(value)) ? formatDateTimeInline(value) : null;
}

type QuotaProps = { billing: GrokQuotaObservation; reference?: string | null };

export function GrokQuotaDetails({ billing, reference }: QuotaProps) {
  const { t, i18n } = useTranslation();
  const number = new Intl.NumberFormat(i18n.resolvedLanguage, { maximumFractionDigits: 1 });
  const windows = [
    { name: "weekly", usage: billing.usagePercent, end: billing.periodEnd, checked: billing.weeklyObservedAt },
    { name: "monthly", usage: billing.usedPercent, end: billing.billingPeriodEnd, checked: billing.monthlyObservedAt },
  ] as const;

  return (
    <div data-testid="grok-billing-observation" className="space-y-2 text-xs whitespace-normal [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 font-medium">
        {reference && <span className="font-mono text-muted-foreground">#{reference}</span>}
        <span>{billing.previousPlan && billing.plan && billing.previousPlan !== billing.plan
          ? `${billing.previousPlan} → ${billing.plan}`
          : t("providerAccounts.grokSetup.billing.plan", { plan: billing.plan ?? t("providerAccounts.grokSetup.billing.unknown") })}</span>
      </div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))] gap-2">
        {windows.map(({ name, usage, end, checked }) => {
          const failed = billing.failedWindows.includes(name);
          const observed = checked ?? (failed ? null : billing.observedAt);
          const remaining = usage !== null && Number.isFinite(usage) && usage >= 0 ? Math.max(0, 100 - usage) : null;
          const boundary = periodEnd(end);
          const hasValue = remaining !== null || boundary || (name === "monthly" && billing.plan);
          const saved = billing.historical || failed;
          return (
            <div key={name} data-testid={`grok-quota-${name}`} className="min-w-0 space-y-1.5 rounded-lg bg-muted/50 p-2.5 tabular-nums">
              <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 font-medium">
                <span>{t(`providerAccounts.grokSetup.billing.${name}`)}</span>
                {saved && <span className="text-amber-800 dark:text-amber-300">
                  {hasValue ? t("providerAccounts.grokSetup.billing.retained") : t("providerAccounts.grokSetup.billing.failed")}
                </span>}
              </div>
              {remaining !== null && usage !== null ? (
                <>
                  <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
                    <span className="font-semibold">{t("providerAccounts.grokSetup.billing.remaining", { value: `${number.format(remaining)}%` })}</span>
                    <span className="text-muted-foreground">{t("providerAccounts.grokSetup.billing.used", { value: `${number.format(usage)}%` })}</span>
                  </div>
                  <div aria-hidden="true" className="h-1 overflow-hidden rounded-full bg-muted-foreground/15">
                    <div className={cn("h-full rounded-full", saved ? "bg-muted-foreground/60" : "bg-primary")} style={{ width: `${remaining}%` }} />
                  </div>
                </>
              ) : <p>{t("providerAccounts.grokSetup.billing.unavailable")}</p>}
              {end && boundary && <p>{t("providerAccounts.grokSetup.billing.end")} <time dateTime={end}>{boundary}</time></p>}
              <p className="text-muted-foreground">
                {observed ? <>{t("providerAccounts.grokSetup.billing.observed")} <time dateTime={observed}>{formatDateTimeInline(observed)}</time></>
                  : t("providerAccounts.grokSetup.billing.unknownTime")}
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}
