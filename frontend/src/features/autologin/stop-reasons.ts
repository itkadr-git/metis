import type { TFunction } from "i18next";

import { isRunning } from "@/features/autologin/queue";
import type { AutologinAccount } from "@/features/autologin/schemas";

export const STOP_REASONS = [
  "email_code", "account_blocked", "bad_password", "bad_totp", "bad_email", "device_disabled",
  "captcha", "phone", "sms", "owner_wait", "browser", "cancelled", "rate_limited", "retry_limit",
  "ambiguous_identity", "other_error", "no_reason",
] as const;

export function isStoppedRecovery(account: AutologinAccount) {
  const { auto } = account;
  return account.poolStatus === "reauth_required" && !isRunning(account)
    && (auto.halt || auto.state === "parked" || auto.failures >= 3 || !!account.emailRecoveryAccountId);
}

function stopReason(account: AutologinAccount, t: TFunction) {
  const { auto } = account;
  const error = auto.error?.trim() || account.error?.trim();
  const stopped = auto.halt || auto.state === "parked" || auto.failures >= 3;
  if (!stopped && !error && !auto.failures && auto.state !== "failed" && auto.state !== "rate_limited") return null;

  const code = STOP_REASONS.find((key) => key === account.stopReason)
    ?? STOP_REASONS.find((key) => key === auto.step)
    ?? (auto.failures >= 3 ? "retry_limit" : undefined);
  if (code && code !== "other_error" && code !== "no_reason") {
    const reason = t(`autologin.stop.${code}`);
    return error && error !== reason ? `${reason} · ${error}` : reason;
  }
  if (error) return error;
  if (stopped) return t("autologin.outcome.unsaved");
  return auto.failures ? t("autologin.reason.failures", { count: auto.failures }) : t("autologin.stop.no_reason");
}

export function signInOutcome(account: AutologinAccount, t: TFunction) {
  const { auto, poolStatus } = account;
  const running = isRunning(account);
  const reason = running ? null : stopReason(account, t);
  const historical = !!reason && !!poolStatus && poolStatus !== "reauth_required";
  let state = auto.state === "idle" ? account.state : auto.state;
  if (running && ["idle", "done", "failed", "parked"].includes(auto.state)) state = "running";
  if (reason && ["idle", "done"].includes(auto.state)) state = "failed";
  const label = historical ? t("autologin.outcome.previous")
    : poolStatus === "reauth_required" && ["active", "done"].includes(state) ? t("dashboard.pool.reauth")
    : t(`autologin.states.${state}`, { defaultValue: account.stateRu || account.state });
  if (!historical) return { label, reason, historical };
  const prefix = poolStatus === "active" ? "active" : poolStatus === "rate_limited" ? "limited" : "history";
  return { label, reason: t(`autologin.outcome.${prefix}`, { reason }), historical };
}
