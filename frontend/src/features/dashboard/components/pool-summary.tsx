import { Gauge, ShieldAlert, Users } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { DashboardPoolSummary } from "@/features/dashboard/schemas";
import { formatCompactNumber } from "@/utils/formatters";

export type PoolSummaryProps = {
  pool: DashboardPoolSummary;
};

export function PoolSummary({ pool }: PoolSummaryProps) {
  const { t } = useTranslation();
  return (
    <section aria-label={t("dashboard.pool.title")} className="grid gap-3 lg:grid-cols-3">
      <div className="rounded-xl border bg-card p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-medium">{t("dashboard.pool.accounts")}</h2>
          <Users className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
        </div>
        <p className="mt-3 text-2xl font-semibold">{pool.totalAccounts}</p>
        <p className="text-xs text-muted-foreground">{t("dashboard.pool.total")}</p>
        <dl className="mt-3 space-y-1 text-xs text-muted-foreground">
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.active")}</dt>
            <dd>{pool.activeAccounts}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.routable")}</dt>
            <dd>{pool.routableAccounts}</dd>
          </div>
        </dl>
      </div>

      <div className="rounded-xl border bg-card p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-medium">{t("dashboard.pool.attention")}</h2>
          <ShieldAlert className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
        </div>
        <dl className="mt-3 space-y-2 text-xs text-muted-foreground">
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.reauth")}</dt>
            <dd className="text-base font-semibold text-foreground">{pool.reauthRequiredAccounts}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.expired")}</dt>
            <dd className="text-base font-semibold text-foreground">{pool.expiredSubscriptionAccounts}</dd>
          </div>
        </dl>
      </div>

      <div className="rounded-xl border bg-card p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-medium">{t("dashboard.pool.capacity")}</h2>
          <Gauge className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
        </div>
        <dl className="mt-3 space-y-1 text-xs text-muted-foreground">
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.capacity5h")}</dt>
            <dd className="text-foreground">{formatCompactNumber(pool.capacityCreditsPrimary)}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.capacity7d")}</dt>
            <dd className="text-foreground">{formatCompactNumber(pool.capacityCreditsSecondary)}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt>{t("dashboard.pool.capacity30d")}</dt>
            <dd className="text-foreground">{formatCompactNumber(pool.capacityCreditsMonthly)}</dd>
          </div>
        </dl>
      </div>
    </section>
  );
}
