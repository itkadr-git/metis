import { ChevronRight, Gauge, ShieldAlert, Users } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { POOL_GROUPS, poolAvailability } from "@/features/accounts/pool-availability";
import { STOP_REASONS } from "@/features/autologin/stop-reasons";
import type { DashboardPoolSummary } from "@/features/dashboard/schemas";
import { grantedScope, useAuthStore, useCanOpenAutologin, usePermission } from "@/features/auth/hooks/use-auth";
import { GrokQuotaDetails } from "@/features/provider-accounts/components/grok-quota-details";
import { canReviewGrokCatalog } from "@/features/provider-accounts/grok-access";
import { useCanReadProviderInventory } from "@/features/provider-accounts/hooks/use-provider-inventory";
import { cn } from "@/lib/utils";
import { formatCompactNumber } from "@/utils/formatters";

export type PoolSummaryProps = {
  pool: DashboardPoolSummary;
};

type Metric = readonly [label: string, value: number | string | undefined, depth?: 1 | 2];

type MetricLinks = Record<string, string | undefined>;

function PoolMetrics({ rows, highlight, links = {} }: { rows: readonly Metric[]; highlight?: string; links?: MetricLinks }) {
  const { t } = useTranslation();
  return (
    <dl className="space-y-1.5">
      {rows.map(([label, value, depth]) => value === undefined ? null : (
        <div key={label} className={cn("relative flex items-baseline justify-between gap-3", depth === 1 && "ps-3", depth === 2 && "ps-6")}>
          <dt className="text-xs text-muted-foreground">
            {links[label] && Number(value) > 0 ? (
              <Link to={links[label]} className="font-medium text-primary underline underline-offset-4 after:absolute after:inset-0">
                {t(`dashboard.pool.${label}`)}
              </Link>
            ) : label.startsWith("autologin.stop.") ? t(label) : t(`dashboard.pool.${label}`)}
          </dt>
          <dd className={cn("text-sm font-semibold tabular-nums", label === "routable" && highlight)}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function signInDetails(pool: DashboardPoolSummary) {
  const {
    autologinCoverage: coverage, autologinReadyAccounts: ready, autologinPendingAccounts: pending,
    autologinStoppedAccounts: stopped, missingSigninCredentialsAccounts: missing,
    autologinAttentionAccounts: alerts, autologinNeedsActionAccounts: action, autologinErrorAccounts: errors,
  } = pool;
  if (coverage === "connector" || coverage === "read_error") {
    return {
      notice: coverage === "connector" ? "coverageConnector" : "coverageReadError",
      records: false,
    };
  }
  // Earlier snapshots used all-zero placeholders when the internal planner did not run.
  const measured = coverage === "measured" || pool.autologinStoppedReasons !== undefined
    || [ready, pending, stopped, missing, alerts].some((count) => count !== undefined && count > 0);
  const recovery = measured && ready !== undefined && pending !== undefined && stopped !== undefined && missing !== undefined
    && ready + pending + stopped + missing === pool.reauthRequiredAccounts;
  const records = measured && action !== undefined && errors !== undefined && alerts === action + errors;
  return { notice: recovery ? undefined : "coverageIncomplete", records };
}

export function PoolSummary({ pool }: PoolSummaryProps) {
  const { t } = useTranslation();
  const attention = pool.reauthRequiredAccounts > 0 || pool.expiredSubscriptionAccounts > 0 || pool.grokReauthRequiredAccounts > 0;
  const { notice, records } = signInDetails(pool);
  const canRead = usePermission("accounts:read");
  const canWrite = usePermission("accounts:write");
  const canReadProviders = useCanReadProviderInventory();
  const permissions = useAuthStore((state) => state.permissions);
  const canReviewGrok = canReadProviders && grantedScope(permissions, "accounts:read") === "all"
    && canReviewGrokCatalog({ canWrite, permissions });
  const missingModels = canReviewGrok ? pool.grokUnsupportedModels : undefined;
  const quotas = canReviewGrok ? pool.grokQuotas : undefined;
  const canAutologin = useCanOpenAutologin();
  const links: MetricLinks = {};
  if (canRead && canWrite) {
    for (const group of POOL_GROUPS) links[group] = `/accounts?provider=codex&availability=${group}`;
    links.reauth = "/accounts?provider=codex&issue=reauth";
    links.rateLimited = "/accounts?provider=codex&issue=limited";
    links.expired = "/accounts?provider=codex&issue=expired";
  }
  if (canRead && canReadProviders) {
    links.grokReauth = "/accounts?provider=grok&issue=reauth";
    links.grokRenewing = "/accounts?provider=grok&issue=renewing";
    links.grokRetry = "/accounts?provider=grok&issue=retry";
  }
  if (canAutologin) links.autologinEmailCode = "/accounts?autologin=1&group=email";
  const availability = poolAvailability(pool);
  const { autologinAttentionReauthRecords, autologinAttentionActiveRecords, autologinAttentionLimitedRecords } = pool;
  const otherRecords = pool.autologinAttentionAccounts === undefined || autologinAttentionReauthRecords === undefined
    || autologinAttentionActiveRecords === undefined || autologinAttentionLimitedRecords === undefined
    ? undefined
    : Math.max(0, pool.autologinAttentionAccounts - autologinAttentionReauthRecords
      - autologinAttentionActiveRecords - autologinAttentionLimitedRecords);
  const stops = pool.autologinStoppedReasons;
  const reasons: Metric[] = [];
  for (const key of STOP_REASONS) {
    const count = stops?.[key];
    if (count) reasons.push([`autologin.stop.${key}`, count, 2]);
  }
  const reconciled = reasons.reduce((sum, [, count]) => sum + Number(count), 0) === pool.autologinStoppedAccounts;
  const recovery: Metric[] = notice ? [] : [
    ["autologinStopped", pool.autologinStoppedAccounts, 1],
    ...(reconciled ? reasons : []),
    ["missingSignin", pool.missingSigninCredentialsAccounts, 1],
    ["autologinReady", pool.autologinReadyAccounts, 1],
    ["autologinPending", pool.autologinPendingAccounts, 1],
    ["autologinRunning", pool.autologinRunningAccounts, 2],
    ["autologinQueued", pool.autologinQueuedAccounts, 2],
    ["autologinCooldown", pool.autologinCooldownAccounts, 2],
  ];
  const grokProgress: Metric[] = [
    ["grokRenewing", pool.grokRenewingAccounts || undefined],
    ["grokRetry", pool.grokRetryAccounts || undefined],
  ];
  const groups = [
    {
      title: "accounts", icon: Users, tone: "text-teal-700 dark:text-teal-300",
      rows: [
        ["total", pool.totalAccounts],
        ["active", pool.activeAccounts],
        ["routable", availability?.routable],
        ["unavailable", availability?.unavailable],
        ["rateLimited", pool.rateLimitedAccounts],
      ],
    },
    {
      title: "attention", icon: ShieldAlert,
      tone: attention ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground",
      rows: [
        ["reauth", pool.reauthRequiredAccounts],
        ["reauthRoutable", availability?.reauthRoutable, 1],
        ["reauthUnavailable", availability?.reauthUnavailable, 1],
        ...recovery,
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

  const hasBlockerCounts = pool.autologinEmailCodeAccounts !== undefined || pool.autologinBlockedAccounts !== undefined;
  const hasRecordBreakdown = autologinAttentionReauthRecords !== undefined || autologinAttentionActiveRecords !== undefined
    || autologinAttentionLimitedRecords !== undefined;

  return (
    <section aria-label={t("dashboard.pool.title")} className="grid gap-3 md:grid-cols-3">
      {groups.map(({ title, icon: Icon, tone, rows }) => (
        <section key={title} className={cn(
          "min-w-0 rounded-xl border bg-card p-4",
          title === "attention" && attention && "border-amber-500/35 bg-amber-50/60 dark:bg-amber-500/5",
        )}>
          <div className="mb-3 flex items-center gap-2">
            <Icon className={cn("size-4 shrink-0", tone)} aria-hidden="true" />
            <h2 className="text-sm font-semibold">{t(`dashboard.pool.${title}`)}</h2>
          </div>
          <PoolMetrics rows={rows} highlight={tone} links={links} />
          {title === "accounts" && (
            <div className="mt-3 space-y-2 border-t pt-3 text-xs leading-relaxed">
              {availability?.reauthRoutable ? (
                <p>{t("dashboard.pool.availabilityEquation", {
                  active: pool.activeAccounts, overlap: availability.reauthRoutable, eligible: availability.routable,
                })}</p>
              ) : null}
              <p className="text-muted-foreground">
                {t(availability ? "dashboard.pool.availabilityNote" : "dashboard.pool.availabilityMissing")}
              </p>
            </div>
          )}
          {title === "attention" && (
            <>
              {notice && (
                <p className="mt-3 border-t pt-3 text-xs leading-relaxed text-muted-foreground">
                  {t(`dashboard.pool.${notice}`)}
                </p>
              )}
              {!notice && hasBlockerCounts && (
                <div className="mt-3 border-t pt-3">
                  <h3 className="mb-1.5 text-xs font-medium">{t("dashboard.pool.reauthBlockers")}</h3>
                  <PoolMetrics links={links} rows={[
                    ["autologinEmailCode", pool.autologinEmailCodeAccounts],
                    ["autologinBlocked", pool.autologinBlockedAccounts],
                  ]} />
                </div>
              )}
              {canRead && (
                <div className="mt-4 flex flex-wrap gap-x-3 gap-y-2 text-xs">
                  <Link className="font-medium text-amber-800 underline-offset-4 hover:underline dark:text-amber-300" to="/accounts">
                    {t("dashboard.pool.accountsAction")}
                  </Link>
                  {canAutologin && (
                    <Link className="font-medium text-amber-800 underline-offset-4 hover:underline dark:text-amber-300" to="/accounts?autologin=1">
                      {t("dashboard.pool.autologinAction")}
                    </Link>
                  )}
                </div>
              )}
            </>
          )}
        </section>
      ))}
      {quotas?.accounts.length ? (
        <section className="min-w-0 space-y-3 rounded-xl border bg-card p-4 md:col-span-3" data-testid="grok-quota-summary">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h2 className="text-sm font-semibold">{t("dashboard.pool.grokQuotas")}</h2>
              <p className="text-xs text-muted-foreground">
                {t("dashboard.pool.grokSample", { shown: quotas.accounts.length, total: quotas.total })}
              </p>
            </div>
            <Link to="/accounts?provider=grok" className="text-xs font-medium text-primary underline underline-offset-4">
              {t("dashboard.pool.grokInventory")}
            </Link>
          </div>
          <ul className={cn("grid gap-4", quotas.accounts.length === 2 && "md:grid-cols-2", quotas.accounts.length === 3 && "lg:grid-cols-3")}>
            {quotas.accounts.map((entry, index) => (
              <li key={`${entry.reference}-${index}`} className="min-w-0">
                <GrokQuotaDetails billing={entry} reference={entry.reference} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {grokProgress.some(([, count]) => count !== undefined) && (
        <section className="min-w-0 space-y-2 rounded-xl border bg-card px-4 py-3 md:col-span-3">
          <h2 className="text-sm font-semibold">{t("dashboard.pool.grokRecovery")}</h2>
          <PoolMetrics rows={grokProgress} links={links} />
        </section>
      )}
      {missingModels?.length ? (
        <section className="min-w-0 rounded-xl border border-amber-500/35 bg-amber-50/60 p-4 md:col-span-3 dark:bg-amber-500/5">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-sm font-semibold">{t("dashboard.pool.grokGaps", { total: missingModels.length })}</h2>
            <Link to="/accounts?provider=grok" className="text-xs font-medium text-primary underline underline-offset-4">
              {t("dashboard.pool.grokAccounts")}
            </Link>
          </div>
          <p className="my-2 text-xs leading-relaxed text-muted-foreground">{t("dashboard.pool.grokGapHint")}</p>
          <ul className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
            {missingModels.map((name) => (
              <li key={name} className="min-w-0 rounded-md border bg-card px-2 py-1 font-mono text-xs [overflow-wrap:anywhere]">
                {name}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {records && <Collapsible className="min-w-0 rounded-xl border bg-card md:col-span-3">
        <CollapsibleTrigger className="group flex w-full items-center gap-2 rounded-xl px-4 py-3 text-left hover:bg-muted/40 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring">
          <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-90" aria-hidden="true" />
          <span className="text-sm font-medium">{t("dashboard.pool.autologinRecords")}</span>
        </CollapsibleTrigger>
        <CollapsibleContent className="space-y-3 border-t p-4">
          <p className="text-xs text-muted-foreground">{t("dashboard.pool.autologinRecordsDescription")}</p>
          <div className="grid gap-4 md:grid-cols-2">
            <PoolMetrics rows={[
              ["autologinAttention", pool.autologinAttentionAccounts],
              ["autologinNeedsAction", pool.autologinNeedsActionAccounts, 1],
              ["autologinErrors", pool.autologinErrorAccounts, 1],
            ]} />
            {hasRecordBreakdown && (
              <div>
                <h3 className="mb-1.5 text-xs font-medium">{t("dashboard.pool.autologinRecordsByStatus")}</h3>
                <PoolMetrics rows={[
                  ["autologinRecordsReauth", autologinAttentionReauthRecords],
                  ["autologinRecordsActive", autologinAttentionActiveRecords],
                  ["autologinRecordsLimited", autologinAttentionLimitedRecords],
                  ["autologinRecordsOther", otherRecords],
                ]} />
              </div>
            )}
          </div>
        </CollapsibleContent>
      </Collapsible>}
    </section>
  );
}
