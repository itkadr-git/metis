import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowRightLeft, ArrowUpCircle, ChevronUp, Tag } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";

import { getDashboardOverview } from "@/features/dashboard/api";
import { DEFAULT_OVERVIEW_TIMEFRAME } from "@/features/dashboard/schemas";
import { getServiceReadiness } from "@/features/health/api";
import { getRuntimeVersion } from "@/features/runtime/api";
import { getSettings } from "@/features/settings/api";
import { ROUTING_STRATEGY_LABEL_KEYS, type RoutingStrategy } from "@/features/settings/routing-labels";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { formatTimeLong } from "@/utils/formatters";

const GITHUB_REPOSITORY_URL = "https://github.com/itkadr-git/metis";
const LATEST_RELEASE_URL = `${GITHUB_REPOSITORY_URL}/releases/latest`;
const STABLE_VERSION = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const STATUS_REFRESH_INTERVAL_MS = 60_000;
const USAGE_FRESHNESS_THRESHOLD_MS = 60_000;
export const STATUS_BAR_DEFAULT_HEIGHT_PX = 40;

export interface StatusBarProps {
  onHeightChange?: (height: number) => void;
}

const EARLY_RESET_STRATEGIES: ReadonlySet<RoutingStrategy> = new Set([
  "usage_weighted",
  "capacity_weighted",
  "fill_first",
]);

function getRoutingLabel(
  t: TFunction,
  strategy: RoutingStrategy,
  sticky: boolean,
  preferEarlier: boolean,
  preferEarlierWindow: "primary" | "secondary",
): string {
  const strategyLabel = t(ROUTING_STRATEGY_LABEL_KEYS[strategy]);
  const stickyLabel = t("statusBar.routingLabels.stickyThreads");
  const stickyShortLabel = t("statusBar.routingLabels.sticky");
  const supportsEarlyReset = EARLY_RESET_STRATEGIES.has(strategy);
  const showEarlyReset = preferEarlier && supportsEarlyReset;
  if (strategy === "single_account") {
    return strategyLabel;
  }
  const earlyResetLabel =
    preferEarlierWindow === "secondary"
      ? t("statusBar.routingLabels.earlyWeeklyReset")
      : t("statusBar.routingLabels.earlyFiveHourReset");
  if (sticky && showEarlyReset) {
    return t("statusBar.routingLabels.withStickyAndEarlyReset", {
      strategy: strategyLabel,
      sticky: stickyShortLabel,
      reset: earlyResetLabel,
    });
  }
  if (sticky) {
    return t("statusBar.routingLabels.withSticky", {
      strategy: strategyLabel,
      sticky: stickyLabel,
    });
  }
  if (showEarlyReset) {
    return t("statusBar.routingLabels.withEarlyReset", {
      strategy: strategyLabel,
      reset: earlyResetLabel,
    });
  }
  return strategyLabel;
}

export function StatusBar({ onHeightChange }: StatusBarProps = {}) {
  const { t } = useTranslation();
  const footerRef = useRef<HTMLElement>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const readinessQuery = useQuery({
    queryKey: ["health", "ready"],
    queryFn: getServiceReadiness,
    refetchInterval: STATUS_REFRESH_INTERVAL_MS,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const { data: lastSyncAt = null } = useQuery({
    queryKey: ["dashboard", "overview", DEFAULT_OVERVIEW_TIMEFRAME],
    queryFn: () => getDashboardOverview({ timeframe: DEFAULT_OVERVIEW_TIMEFRAME }),
    refetchInterval: STATUS_REFRESH_INTERVAL_MS,
    refetchIntervalInBackground: false,
    select: (data) => data.lastSyncAt,
  });

  const { data: settings } = useQuery({
    queryKey: ["settings", "detail"],
    queryFn: getSettings,
  });
  const { data: runtimeVersion } = useQuery({
    queryKey: ["runtime", "version"],
    queryFn: getRuntimeVersion,
    retry: false,
    staleTime: 6 * 60 * 60 * 1000,
  });
  const dateDisplayFormat = useDateDisplayFormatStore((state) => state.dateDisplayFormat);
  const lastSync = formatTimeLong(lastSyncAt, dateDisplayFormat);
  const [isUsageSynced, setIsUsageSynced] = useState(false);
  useEffect(() => {
    function check() {
      setIsUsageSynced(
        lastSyncAt
          ? Date.now() - new Date(lastSyncAt).getTime() < USAGE_FRESHNESS_THRESHOLD_MS
          : false,
      );
    }
    check();
    const id = setInterval(check, 10_000);
    return () => clearInterval(id);
  }, [lastSyncAt]);
  const serviceReadiness = readinessQuery.isPending
    ? "checking"
    : !readinessQuery.isError && readinessQuery.data?.status === "ok"
      ? "ready"
      : "notReady";
  const serviceStatusLabel = t(`statusBar.${serviceReadiness}`);
  const usageStatusLabel = t(isUsageSynced ? "statusBar.synced" : "statusBar.stale");

  const routingLabel = settings
    ? getRoutingLabel(
        t,
        settings.routingStrategy,
        settings.stickyThreadsEnabled,
        settings.preferEarlierResetAccounts,
        settings.preferEarlierResetWindow,
      )
    : "—";
  const currentVersion = runtimeVersion?.currentVersion ?? __APP_VERSION__;
  const latestVersion = runtimeVersion?.latestVersion ?? null;
  const showUpdateAvailable =
    runtimeVersion?.updateAvailable === true &&
    runtimeVersion.releaseUrl === LATEST_RELEASE_URL &&
    latestVersion !== null && STABLE_VERSION.test(latestVersion);
  const updateLabel = latestVersion
    ? t("statusBar.updateAvailableWithVersion", { version: latestVersion })
    : t("statusBar.updateAvailable");

  useLayoutEffect(() => {
    const footer = footerRef.current;
    if (!footer || !onHeightChange) {
      return;
    }

    const reportHeight = () => {
      onHeightChange(Math.max(STATUS_BAR_DEFAULT_HEIGHT_PX, footer.offsetHeight));
    };
    reportHeight();

    const observer = new ResizeObserver(reportHeight);
    observer.observe(footer);
    return () => observer.disconnect();
  }, [onHeightChange]);

  return (
    <footer
      ref={footerRef}
      className="fixed bottom-0 left-[var(--metis-nav,0px)] right-0 z-20 border-t bg-card/95 px-4 py-2 backdrop-blur-md sm:px-6"
    >
      <div className="mx-auto flex w-full max-w-[1500px] items-center gap-2 text-xs text-muted-foreground sm:gap-4">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 sm:gap-x-5">
          <span className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 rounded-full ${
                serviceReadiness === "ready"
                  ? "bg-emerald-500"
                  : serviceReadiness === "checking"
                    ? "bg-amber-500"
                    : "bg-red-500"
              }`}
            />
            <span className="font-medium">{t("statusBar.serviceReady")}</span>{" "}
            <span>{serviceStatusLabel}</span>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 rounded-full ${
                isUsageSynced ? "bg-emerald-500" : "bg-amber-500"
              }`}
            />
            <span className="font-medium">{t("statusBar.usageSynced")}</span>{" "}
            <span>{usageStatusLabel}</span>
            <span className={detailsOpen ? "inline" : "hidden sm:inline"}>· {lastSync.time}</span>
          </span>
          <span id="status-routing" className={`${detailsOpen ? "inline-flex" : "hidden sm:inline-flex"} min-w-0 flex-wrap items-center gap-x-1.5`}>
            <ArrowRightLeft className="h-3 w-3" aria-hidden="true" />
            <span className="font-medium">{t("statusBar.routing")}</span> {routingLabel}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <Tag className="h-3 w-3" aria-hidden="true" />
            <span className="font-medium">{t("statusBar.version")}</span> {currentVersion}
            {showUpdateAvailable ? (
              <a
                aria-label={updateLabel}
                className="inline-flex h-4 w-4 items-center justify-center rounded-full text-amber-500 transition-colors hover:text-amber-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-500/60 focus-visible:ring-offset-2"
                href={LATEST_RELEASE_URL}
                rel="noreferrer"
                target="_blank"
                title={updateLabel}
              >
                <ArrowUpCircle className="h-3.5 w-3.5" aria-hidden="true" />
              </a>
            ) : null}
          </span>
        </div>
        <button
          type="button"
          aria-label={t("common.actions.details")}
          aria-expanded={detailsOpen}
          aria-controls="status-routing"
          className="ml-auto grid size-8 shrink-0 place-items-center rounded-lg border sm:hidden"
          onClick={() => setDetailsOpen((open) => !open)}
        >
          <ChevronUp aria-hidden="true" className={`size-4 ${detailsOpen ? "rotate-180" : ""}`} />
        </button>
        <a
          aria-label={t("statusBar.repositoryLabel")}
          className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-border/70 bg-background/70 text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 sm:ml-auto"
          href={GITHUB_REPOSITORY_URL}
          rel="noreferrer"
          target="_blank"
          title="GitHub"
        >
          <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
            <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82A7.63 7.63 0 0 1 8 3.86c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z" />
          </svg>
        </a>
      </div>
    </footer>
  );
}
