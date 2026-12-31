import type { AutologinAccount } from "@/features/autologin/schemas";

export const AUTOLOGIN_FILTERS = ["running", "queued", "attention", "errors", "done", "idle", "all"] as const;
export type AutologinFilter = typeof AUTOLOGIN_FILTERS[number];
type Category = Exclude<AutologinFilter, "all">;
type QueueRow = { account: AutologinAccount; category: Category };

export type EmailRecovery = AutologinAccount & { emailRecoveryAccountId: string };

export function emailRecoveries(accounts: AutologinAccount[]) {
  const rows = accounts.filter((account): account is EmailRecovery =>
    account.provider === "openai" && account.auto.step === "email_code" && !!account.emailRecoveryAccountId
    && (account.poolStatus == null || account.poolStatus === "reauth_required"),
  );
  const counts = new Map<string, number>();
  for (const { emailRecoveryAccountId: id } of rows) counts.set(id, (counts.get(id) ?? 0) + 1);
  return rows.filter((row) => counts.get(row.emailRecoveryAccountId) === 1);
}

export function isRunning({ auto }: AutologinAccount) {
  return auto.attemptActive || auto.window || auto.state === "auto_login" || auto.state === "running";
}

function accountCategory(account: AutologinAccount): Category {
  const { auto } = account;
  if (isRunning(account)) return "running";
  if (["need_phone", "need_sms_code", "need_help", "waiting_owner", "parked"].includes(auto.state)) return "attention";
  if (auto.state === "failed" || auto.state === "rate_limited" || auto.halt || account.error || auto.error) return "errors";
  if (account.queue) return "queued";
  if (account.state === "done" || auto.state === "done") return "done";
  return "idle";
}

export function groupQueue(accounts: AutologinAccount[]) {
  const groups: Record<AutologinFilter, QueueRow[]> = {
    running: [], queued: [], attention: [], errors: [], done: [], idle: [], all: [],
  };
  for (const account of accounts) {
    const row = { account, category: accountCategory(account) };
    groups.all.push(row);
    groups[row.category].push(row);
  }
  groups.queued.sort((a, b) => (a.account.queue?.pos ?? 0) - (b.account.queue?.pos ?? 0));
  return groups;
}
