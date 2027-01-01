import { useTranslation } from "react-i18next";

import { poolAvailability, type PoolCounts } from "@/features/accounts/pool-availability";
import type { AccountSummary } from "@/features/dashboard/schemas";

type AccountSummaryLineProps = {
  accounts: AccountSummary[];
  pool?: PoolCounts | null;
};

export function AccountSummaryLine({ accounts, pool }: AccountSummaryLineProps) {
  const { t } = useTranslation();
  const registeredCount = pool?.totalAccounts ?? accounts.length;
  const activeCount = pool?.activeAccounts ?? accounts.filter((row) => (row.storedStatus ?? row.status) === "active").length;
  const availability = pool && poolAvailability(pool);

  return (
    <div
      data-testid="dashboard-account-summary-line"
      className="flex min-w-0 flex-wrap items-center gap-1.5 text-xs text-muted-foreground"
    >
      <span>
        <span className="font-semibold tabular-nums text-foreground">{registeredCount}</span>{" "}
        {t("dashboard.accounts.summary.registered")}
      </span>
      <span>
        <span className="mr-1.5 text-border">·</span>
        <span className="font-semibold tabular-nums text-foreground">{activeCount}</span>{" "}
        {t("dashboard.accounts.summary.active")}
      </span>
      {availability && <>
        <span>
          <span className="mr-1.5 text-border">·</span>
          <span className="font-semibold tabular-nums text-emerald-600 dark:text-emerald-400">{availability.routable}</span>{" "}
          {t("dashboard.accounts.summary.eligible")}
        </span>
        <span>
          <span className="mr-1.5 text-border">·</span>
          <span className="font-semibold tabular-nums text-red-600 dark:text-red-400">{availability.unavailable}</span>{" "}
          {t("dashboard.accounts.summary.unavailable")}
        </span>
      </>}
    </div>
  );
}
