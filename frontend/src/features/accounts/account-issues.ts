import type { AccountSummary } from "@/features/accounts/schemas";
import type { AccountScope, ProviderInventory } from "@/features/provider-accounts/hooks/use-provider-inventory";
import { grokProgress, visibleGeminiSetup, type ProviderAccount } from "@/features/provider-accounts/schemas";

export const ACCOUNT_ISSUES = ["attention", "reauth", "limited", "quota", "expired", "blocked", "source", "renewing", "retry"] as const;
export type AccountIssue = (typeof ACCOUNT_ISSUES)[number];
type Reason = Exclude<AccountIssue, "attention">;
export type IssueCounts = Record<AccountIssue, number>;

export function isProgress(reason: AccountIssue) {
  return reason === "renewing" || reason === "retry";
}

export function codexReasons(row: AccountSummary, utcDay: string): Reason[] {
  const reasons: Reason[] = [];
  const status = row.storedStatus ?? row.status;
  if (status === "reauth_required") reasons.push("reauth");
  if (status === "rate_limited") reasons.push("limited");
  if (status === "deactivated") reasons.push("blocked");
  if (row.status === "quota_exceeded") reasons.push("quota");
  if (row.subscriptionExpiresOn && row.subscriptionExpiresOn < utcDay) reasons.push("expired");
  return reasons;
}

export function providerReasons(row: ProviderAccount, showGemini: boolean): Reason[] {
  if (row.state === "reauth_required") return ["reauth"];
  if (row.state === "banned") return ["blocked"];
  if (row.state !== "active") return [];
  const progress = grokProgress(row);
  if (progress) return [progress];
  const setup = row.provider === "cursor" || row.provider === "grok"
    ? row.sourceSetup : visibleGeminiSetup(row, showGemini);
  switch (setup?.status) {
    case "grant_rejected":
    case "reauth_required": return ["reauth"];
    case "project_denied":
    case "source_disabled":
    case "not_configured":
    case "not_synced":
    case "review_required":
    case "catalog_unavailable":
    case "setup_failed":
    case "superseded": return ["source"];
    default: return [];
  }
}

export function selectIssueRows(
  scope: AccountScope,
  issue: AccountIssue | undefined,
  codex: AccountSummary[] | undefined,
  inventory: Pick<ProviderInventory, "accounts" | "geminiOperatorId">,
  utcDay: string,
) {
  const counts: IssueCounts = {
    attention: 0, reauth: 0, limited: 0, quota: 0, expired: 0, blocked: 0, source: 0, renewing: 0, retry: 0,
  };
  function include(reasons: Reason[]) {
    const needsAttention = reasons.some((reason) => !isProgress(reason));
    if (needsAttention) counts.attention += 1;
    for (const reason of reasons) counts[reason] += 1;
    if (!issue) return true;
    return issue === "attention" ? needsAttention : reasons.includes(issue);
  }
  const codexRows = scope === "codex" || scope === "all"
    ? codex?.filter((row) => include(codexReasons(row, utcDay))) : [];
  const providers = scope === "codex" ? [] : inventory.accounts?.filter((row) =>
    (scope === "all" || row.provider === scope) && include(providerReasons(row, !!inventory.geminiOperatorId)),
  );
  return { counts: codexRows && providers ? counts : undefined, codexRows, providers };
}
