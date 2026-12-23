import { create } from "zustand";

import type { AccountListSort, AccountListSortKey } from "@/features/dashboard/components/account-list";
import { readPreference, savePreference } from "@/lib/appearance-storage";

const ACCOUNT_BURNRATE_STORAGE_KEY = "codex-lb-account-burnrate-enabled";
const ACCOUNT_VIEW_MODE_STORAGE_KEY = "codex-lb-dashboard-account-view-mode";
const ACCOUNT_LIST_SORT_STORAGE_KEY = "codex-lb-dashboard-account-list-sort";
const DASHBOARD_REFRESH_STORAGE_KEY = "codex-lb-dashboard-refresh-seconds";
export const DASHBOARD_DISPLAY_MODE_STORAGE_KEY = "codex-lb-dashboard-display-mode";

export type DashboardRefreshSeconds = 5 | 15 | 30 | 60;

export type DashboardAccountViewMode = "cards" | "list" | "compact";

export type DashboardDisplayMode = "weeklyPace" | "requestHeatmap";

type DashboardPreferencesState = {
  accountBurnrateEnabled: boolean;
  accountViewMode: DashboardAccountViewMode;
  accountListSort: AccountListSort;
  refreshSeconds: DashboardRefreshSeconds;
  dashboardDisplayMode: DashboardDisplayMode;
  initialized: boolean;
  initializePreferences: () => void;
  setAccountBurnrateEnabled: (enabled: boolean) => void;
  setAccountViewMode: (mode: DashboardAccountViewMode) => void;
  setAccountListSort: (sort: AccountListSort) => void;
  setRefreshSeconds: (seconds: DashboardRefreshSeconds) => void;
  setDashboardDisplayMode: (mode: DashboardDisplayMode) => void;
};

const ACCOUNT_LIST_SORT_KEYS: AccountListSortKey[] = [
  "account",
  "status",
  "plan",
  "quota",
  "subscriptionCredits",
  "purchasedCredits",
  "warmup",
];

function isAccountListSortKey(value: unknown): value is AccountListSortKey {
  return typeof value === "string" && ACCOUNT_LIST_SORT_KEYS.includes(value as AccountListSortKey);
}

function readStoredAccountBurnrateEnabled(): boolean | null {
  const stored = readPreference(ACCOUNT_BURNRATE_STORAGE_KEY);
  if (stored === "true") {
    return true;
  }
  if (stored === "false") {
    return false;
  }
  return null;
}

function readStoredAccountViewMode(): DashboardAccountViewMode | null {
  const stored = readPreference(ACCOUNT_VIEW_MODE_STORAGE_KEY);
  return stored === "cards" || stored === "list" || stored === "compact" ? stored : null;
}

function readStoredAccountListSort(): AccountListSort {
  const stored = readPreference(ACCOUNT_LIST_SORT_STORAGE_KEY);
  if (!stored) {
    return null;
  }
  try {
    const parsed = JSON.parse(stored) as { key?: unknown; direction?: unknown };
    if (parsed.key === "credits") {
      parsed.key = "purchasedCredits";
    }
    if (
      isAccountListSortKey(parsed.key) &&
      (parsed.direction === "asc" || parsed.direction === "desc")
    ) {
      return { key: parsed.key, direction: parsed.direction };
    }
  } catch {
    return null;
  }
  return null;
}

function readStoredRefreshSeconds(): DashboardRefreshSeconds | null {
  const numeric = Number(readPreference(DASHBOARD_REFRESH_STORAGE_KEY));
  return numeric === 5 || numeric === 15 || numeric === 30 || numeric === 60
    ? numeric
    : null;
}

function readStoredDashboardDisplayMode(): DashboardDisplayMode | null {
  const stored = readPreference(DASHBOARD_DISPLAY_MODE_STORAGE_KEY);
  return stored === "weeklyPace" || stored === "requestHeatmap" ? stored : null;
}

function persistAccountBurnrateEnabled(enabled: boolean): void {
  savePreference(ACCOUNT_BURNRATE_STORAGE_KEY, String(enabled));
}

function persistAccountViewMode(mode: DashboardAccountViewMode): void {
  savePreference(ACCOUNT_VIEW_MODE_STORAGE_KEY, mode);
}

function persistAccountListSort(sort: AccountListSort): void {
  savePreference(ACCOUNT_LIST_SORT_STORAGE_KEY, sort === null ? null : JSON.stringify(sort));
}

function persistRefreshSeconds(seconds: DashboardRefreshSeconds): void {
  savePreference(DASHBOARD_REFRESH_STORAGE_KEY, String(seconds));
}

function persistDashboardDisplayMode(mode: DashboardDisplayMode): void {
  savePreference(DASHBOARD_DISPLAY_MODE_STORAGE_KEY, mode);
}

export const useDashboardPreferencesStore = create<DashboardPreferencesState>((set) => ({
  accountBurnrateEnabled: true,
  accountViewMode: "cards",
  accountListSort: null,
  refreshSeconds: 15,
  dashboardDisplayMode: "weeklyPace",
  initialized: false,
  initializePreferences: () => {
    const accountBurnrateEnabled = readStoredAccountBurnrateEnabled() ?? true;
    const accountViewMode = readStoredAccountViewMode() ?? "cards";
    const accountListSort = readStoredAccountListSort();
    const refreshSeconds = readStoredRefreshSeconds() ?? 15;
    const dashboardDisplayMode = readStoredDashboardDisplayMode() ?? "weeklyPace";
    persistAccountBurnrateEnabled(accountBurnrateEnabled);
    persistAccountViewMode(accountViewMode);
    persistAccountListSort(accountListSort);
    persistRefreshSeconds(refreshSeconds);
    persistDashboardDisplayMode(dashboardDisplayMode);
    set({
      accountBurnrateEnabled,
      accountViewMode,
      accountListSort,
      refreshSeconds,
      dashboardDisplayMode,
      initialized: true,
    });
  },
  setAccountBurnrateEnabled: (enabled) => {
    persistAccountBurnrateEnabled(enabled);
    set({ accountBurnrateEnabled: enabled, initialized: true });
  },
  setAccountViewMode: (mode) => {
    persistAccountViewMode(mode);
    set({ accountViewMode: mode, initialized: true });
  },
  setAccountListSort: (sort) => {
    persistAccountListSort(sort);
    set({ accountListSort: sort, initialized: true });
  },
  setRefreshSeconds: (seconds) => {
    persistRefreshSeconds(seconds);
    set({ refreshSeconds: seconds, initialized: true });
  },
  setDashboardDisplayMode: (mode) => {
    persistDashboardDisplayMode(mode);
    set({ dashboardDisplayMode: mode, initialized: true });
  },
}));
