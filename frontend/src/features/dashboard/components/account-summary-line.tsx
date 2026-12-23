import { useTranslation } from "react-i18next";

import type { AccountSummary } from "@/features/dashboard/schemas";
import { normalizeStatus } from "@/utils/account-status";

type AccountSummaryLineProps = {
  accounts: AccountSummary[];
};

export function AccountSummaryLine({ accounts }: AccountSummaryLineProps) {
  const { t } = useTranslation();
  const registeredCount = accounts.length;
  const activeCount = accounts.filter((account) => normalizeStatus(account.status) === "active").length;
  const unavailableCount = registeredCount - activeCount;

  return (
    <div
      data-testid="dashboard-account-summary-line"
      className="flex min-w-0 flex-wrap items-center gap-1.5 text-xs"
    >
      <span className="text-muted-foreground">
        <span className="font-semibold tabular-nums text-foreground">{registeredCount}</span>{" "}
        {t("dashboard.accounts.summary.registered")}
      </span>
      <span className="text-muted-foreground">
        <span className="mr-1.5 text-border">·</span>
        <span className="font-semibold tabular-nums text-emerald-600 dark:text-emerald-400">{activeCount}</span>{" "}
        {t("dashboard.accounts.summary.active")}
      </span>
      <span className="text-muted-foreground">
        <span className="mr-1.5 text-border">·</span>
        <span className="font-semibold tabular-nums text-red-600 dark:text-red-400">{unavailableCount}</span>{" "}
        {t("dashboard.accounts.summary.unavailable")}
      </span>
    </div>
  );
}
