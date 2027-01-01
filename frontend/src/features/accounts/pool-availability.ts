import type { AccountSummary } from "@/features/accounts/schemas";
import type { DashboardPoolSummary } from "@/features/dashboard/schemas";

export const POOL_GROUPS = ["total", "active", "routable", "unavailable", "reauthRoutable", "reauthUnavailable"] as const;
export type PoolGroup = (typeof POOL_GROUPS)[number];
export type PoolCounts = Pick<DashboardPoolSummary,
  "totalAccounts" | "activeAccounts" | "routableAccounts" | "reauthRequiredAccounts" | "reauthRoutableAccounts"
>;

export function poolAvailability(pool: PoolCounts) {
  const { totalAccounts: total, activeAccounts: active, routableAccounts: eligible,
    reauthRequiredAccounts: reauth, reauthRoutableAccounts: overlap } = pool;
  if (active + reauth > total || eligible < active || eligible > active + reauth ||
    (overlap !== undefined && active + overlap !== eligible)) return undefined;
  return {
    routable: eligible,
    unavailable: total - eligible,
    reauthRoutable: overlap,
    reauthUnavailable: overlap === undefined ? undefined : reauth - overlap,
  };
}

export function poolGroupRows(group: PoolGroup, accounts: AccountSummary[]): AccountSummary[] | undefined {
  if (group === "total") return accounts;
  if (group === "active") return accounts.filter((row) => (row.storedStatus ?? row.status) === "active");
  const rows = group === "reauthRoutable" || group === "reauthUnavailable"
    ? accounts.filter((row) => (row.storedStatus ?? row.status) === "reauth_required")
    : accounts;
  if (rows.some((row) => row.poolRoutable === undefined)) return undefined;
  const eligible = group === "routable" || group === "reauthRoutable";
  return rows.filter((row) => row.poolRoutable === eligible);
}
