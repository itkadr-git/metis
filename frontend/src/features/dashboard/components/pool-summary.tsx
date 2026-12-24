import { Gauge, ShieldAlert, Users } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

import type { DashboardPoolSummary } from "@/features/dashboard/schemas";
import { cn } from "@/lib/utils";
import { formatCompactNumber } from "@/utils/formatters";

export type PoolSummaryProps = {
  pool: DashboardPoolSummary;
};

export function PoolSummary({ pool }: PoolSummaryProps) {
  const { t } = useTranslation();
  const attention = pool.autologinAttentionAccounts > 0 || pool.reauthRequiredAccounts > 0 || pool.expiredSubscriptionAccounts > 0 || pool.grokReauthRequiredAccounts > 0;
  const groups = [
    {
      title: "accounts", icon: Users, tone: "text-teal-700 dark:text-teal-300",
      rows: [
        ["total", pool.totalAccounts],
        ["active", pool.activeAccounts],
        ["routable", pool.routableAccounts],
      ],
    },
    {
      title: "attention", icon: ShieldAlert,
      tone: attention ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground",
      rows: [
        ["autologinAttention", pool.autologinAttentionAccounts],
        ["autologinNeedsAction", pool.autologinNeedsActionAccounts],
        ["autologinErrors", pool.autologinErrorAccounts],
        ["reauth", pool.reauthRequiredAccounts],
        ["autologinReady", pool.autologinReadyAccounts],
        ["autologinPending", pool.autologinPendingAccounts],
        ["autologinStopped", pool.autologinStoppedAccounts],
        ["missingSignin", pool.missingSigninCredentialsAccounts],
        ["grokReauth", pool.grokReauthRequiredAccounts],
        ["expired", pool.expiredSubscriptionAccounts],
      ],
    },
    {
      title: "capacity", icon: Gauge, tone: "text-blue-700 dark:text-blue-300",
      rows: [
        ["capacity5h", formatCompactNumber(pool.capacityCreditsPrimary)],
        ["capacity7d", formatCompactNumber(pool.capacityCreditsSecondary)],
        ["capacity30d", formatCompactNumber(pool.capacityCreditsMonthly)],
      ],
    },
  ] as const;

  return (
    <section aria-label={t("dashboard.pool.title")} className="grid gap-3 md:grid-cols-3">
      {groups.map(({ title, icon: Icon, tone, rows }) => (
        <div key={title} className={cn(
          "min-w-0 rounded-xl border bg-card p-4",
          title === "attention" && attention && "border-amber-500/35 bg-amber-50/60 dark:bg-amber-500/5",
        )}>
          <div className="mb-3 flex items-center gap-2">
            <Icon className={cn("size-4 shrink-0", tone)} aria-hidden="true" />
            <h2 className="text-sm font-semibold">{t(`dashboard.pool.${title}`)}</h2>
          </div>
          <dl className="space-y-1.5">
            {rows.map(([label, value]) => (
              <div key={label} className="flex items-baseline justify-between gap-3">
                <dt className="text-xs text-muted-foreground">{t(`dashboard.pool.${label}`)}</dt>
                <dd className={cn(
                  "text-sm font-semibold tabular-nums",
                  (label === "routable" || (title === "attention" && value !== 0)) && tone,
                )}>{value}</dd>
              </div>
            ))}
          </dl>
          {title === "attention" ? (
            <div className="mt-4 flex flex-wrap gap-x-3 gap-y-2 text-xs">
              <Link className="font-medium text-amber-800 underline-offset-4 hover:underline dark:text-amber-300" to="/accounts">
                {t("dashboard.pool.accountsAction")}
              </Link>
              <Link className="font-medium text-amber-800 underline-offset-4 hover:underline dark:text-amber-300" to="/accounts?autologin=1">
                {t("dashboard.pool.autologinAction")}
              </Link>
            </div>
          ) : null}
        </div>
      ))}
    </section>
  );
}
