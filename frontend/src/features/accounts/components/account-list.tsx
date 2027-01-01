import { ChevronDown, ChevronUp, Plus, RotateCcw, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { AccountListItem } from "@/features/accounts/components/account-list-item";
import { AddAccountDialog } from "@/features/accounts/components/add-account-dialog";
import { PoolRemovalDialog, type PoolRemovalTarget } from "@/features/accounts/components/pool-removal-dialog";
import { WindowsOauthHelp } from "@/features/accounts/components/windows-oauth-help";
import type { AccountSummary } from "@/features/accounts/schemas";
import {
  ACCOUNT_SORT_OPTIONS,
  DEFAULT_ACCOUNT_SORT_MODE,
  matchesAccount,
  sortAccountsForDisplay,
  type AccountSortMode,
} from "@/features/accounts/sorting";
import { useAccountQuotaDisplayStore } from "@/hooks/use-account-quota-display";
import { cn } from "@/lib/utils";
import { formatSlug } from "@/utils/formatters";
import { normalizeStatus } from "@/utils/account-status";

const ALL_PLANS = "all";

const STATUS_FILTER_OPTIONS = ["all", "active", "paused", "rate_limited", "quota_exceeded", "reauth_required", "deactivated"];

export type AccountListProps = {
  accounts: AccountSummary[];
  inventorySearch?: string;
  selectedAccountId: string | null;
  onSelect: (accountId: string) => void;
  onOpenImport: () => void;
  onOpenOauth: () => void;
  onOpenAutologin?: () => void;
  /** Number of accounts that can redeem a reset credit; the action is hidden at zero. */
  redeemAllAccountCount?: number;
  onRedeemAllResetCredits?: () => void;
  sortMode?: AccountSortMode;
  onSortModeChange?: (sortMode: AccountSortMode) => void;
  showResetCreditBadges?: boolean;
  readOnly?: boolean;
};

export function AccountList({
  accounts,
  inventorySearch,
  selectedAccountId,
  onSelect,
  onOpenImport,
  onOpenOauth,
  onOpenAutologin,
  redeemAllAccountCount = 0,
  onRedeemAllResetCredits,
  sortMode,
  onSortModeChange,
  showResetCreditBadges = true,
  readOnly = false,
}: AccountListProps) {
  const { t } = useTranslation();
  const [localSearch, setSearch] = useState("");
  const search = inventorySearch ?? localSearch;
  const [planFilter, setPlanFilter] = useState(ALL_PLANS);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [helpOpen, setHelpOpen] = useState(false);
  const [chooserOpen, setChooserOpen] = useState(false);
  const quotaDisplay = useAccountQuotaDisplayStore((s) => s.quotaDisplay);
  const activeSortMode = sortMode ?? DEFAULT_ACCOUNT_SORT_MODE;

  const plans = useMemo(
    () => [...new Set(accounts.map((account) => account.planType).filter(Boolean))].sort(),
    [accounts],
  );
  const selectedPlan = plans.find((plan) => `plan:${plan}` === planFilter);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return sortAccountsForDisplay(accounts, quotaDisplay, activeSortMode).filter((account) => {
      if (selectedPlan && account.planType !== selectedPlan) {
        return false;
      }
      if (statusFilter !== "all" && account.status !== statusFilter) {
        return false;
      }
      return matchesAccount(account, needle);
    });
  }, [accounts, quotaDisplay, search, statusFilter, activeSortMode, selectedPlan]);

  const eligible = useMemo(() => readOnly ? [] : filtered.map(({ accountId, displayName, email, status, storedStatus }) => ({
    accountId, label: displayName && displayName !== email ? `${displayName} · ${email}` : email, status, storedStatus,
  })), [filtered, readOnly]);
  const [checked, setChecked] = useState<ReadonlySet<string>>(new Set());
  const [review, setReview] = useState<PoolRemovalTarget[] | null>(null);
  const selected = eligible.filter(({ accountId }) => checked.has(accountId));
  const visibleChecked = new Set(selected.map(({ accountId }) => accountId));
  if (visibleChecked.size < checked.size) setChecked(visibleChecked);
  if (readOnly && review) setReview(null);

  return (
    <div className="flex max-h-[calc(100dvh-14rem)] min-h-0 min-w-0 flex-1 flex-col gap-2 max-sm:max-h-none">
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {inventorySearch === undefined ? (
          <div className="relative min-w-0">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground/60" aria-hidden />
            <Input
              placeholder={t("accounts.list.searchPlaceholder")}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              className="h-8 pl-8"
            />
          </div>
        ) : (
          <span className="self-center text-sm font-medium">ChatGPT / Codex</span>
        )}
        <Select value={selectedPlan ? planFilter : ALL_PLANS} onValueChange={setPlanFilter}>
          <SelectTrigger size="sm" className="w-full min-w-0" aria-label={t("accounts.list.planFilterAria")}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_PLANS}>{t("accounts.list.allPlans")}</SelectItem>
            {plans.map((plan) => (
              <SelectItem key={plan} value={`plan:${plan}`}>{formatSlug(plan)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={statusFilter} onValueChange={setStatusFilter}>
          <SelectTrigger
            size="sm"
            className="w-full min-w-0"
            aria-label={t("accounts.list.statusFilterAria")}
          >
            <SelectValue placeholder={t("accounts.list.statusPlaceholder")} />
          </SelectTrigger>
          <SelectContent>
            {STATUS_FILTER_OPTIONS.map((option) => (
              <SelectItem key={option} value={option}>
                {option === "all" ? t("accounts.list.allStatuses") : t(`accounts.statusFilters.${option}`, { defaultValue: formatSlug(option) })}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={activeSortMode}
          onValueChange={(nextMode) => onSortModeChange?.(nextMode as AccountSortMode)}
        >
          <SelectTrigger
            size="sm"
            className="w-full min-w-0"
            aria-label={t("accounts.list.sortAria")}
          >
            <SelectValue placeholder={t("accounts.list.sortPlaceholder")} />
          </SelectTrigger>
          <SelectContent>
            {ACCOUNT_SORT_OPTIONS.map((option) => (
              <SelectItem key={option.value} value={option.value}>
                {t(`accounts.sort.${option.value}`, { defaultValue: option.label })}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className={cn("flex flex-wrap items-center gap-3", readOnly ? "justify-end" : "justify-between")}>
        {readOnly ? null : (
          <Button
            type="button"
            variant="link"
            size="sm"
            className="h-auto px-0 text-xs"
            onClick={() => setHelpOpen((current) => !current)}
          >
            {t("accounts.list.needHelp")}
            {helpOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </Button>
        )}
        <Button
          type="button"
          size="sm"
          className="gap-1.5"
          disabled={readOnly}
          onClick={() => setChooserOpen(true)}
        >
          <Plus className="h-3.5 w-3.5" />
          {t("accounts.list.addAccount")}
        </Button>
      </div>

      {!readOnly && onRedeemAllResetCredits && redeemAllAccountCount > 0 ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="w-full gap-1.5"
          onClick={onRedeemAllResetCredits}
        >
          <RotateCcw className="h-3.5 w-3.5" />
          {t("accounts.list.redeemAll", { count: redeemAllAccountCount })}
        </Button>
      ) : null}

      {helpOpen && !readOnly ? <WindowsOauthHelp /> : null}

      {!readOnly && accounts.length > 0 ? (
        <div className="grid grid-cols-2 gap-1 [&_button]:h-auto [&_button]:min-h-8 [&_button]:whitespace-normal [&_button]:px-1">
          <Button type="button" size="sm" variant="outline" disabled={selected.length === eligible.length}
            onClick={() => setChecked(new Set(eligible.map(({ accountId }) => accountId)))}>
            {t("accounts.bulk.selectFiltered")}
          </Button>
          <Button type="button" size="sm" variant="outline" disabled={!selected.length} onClick={() => setChecked(new Set())}>
            {t("accounts.bulk.clear")}
          </Button>
          <Button type="button" size="sm" variant="outline" className="col-span-2 text-destructive"
            disabled={!selected.length} onClick={() => setReview(selected)}>
            {t("accounts.bulk.review", { count: selected.length })}
          </Button>
        </div>
      ) : null}
      {!readOnly && review ? (
        <PoolRemovalDialog targets={review} eligible={eligible} onClose={() => setReview(null)}
          onRemoved={(ids) => setChecked((previous) => {
            const next = new Set(previous);
            for (const id of ids) next.delete(id);
            return next;
          })} />
      ) : null}

      <div
        className="flex-1 min-h-0 space-y-0.5 overflow-y-auto p-1 max-sm:max-h-[55dvh]"
        data-testid="account-list-scroll-region"
      >
        {filtered.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed p-6 text-center">
            <p className="text-sm font-medium text-muted-foreground">
              {accounts.length === 0 ? t("accounts.list.emptyTitle") : t("accounts.list.noMatches")}
            </p>
            <p className="text-xs text-muted-foreground/70">
              {accounts.length === 0 ? t("accounts.list.emptyDescription") : t("accounts.list.adjustFilters")}
            </p>
          </div>
        ) : (
          filtered.map((account) => (
            <div key={account.accountId} className="flex min-w-0 items-center">
              {!readOnly ? (
                <label className="flex size-9 shrink-0 cursor-pointer items-center justify-center">
                  <input type="checkbox" className="size-4 cursor-pointer accent-primary"
                    aria-label={t("accounts.bulk.select", { id: account.accountId })}
                    checked={checked.has(account.accountId)}
                    onChange={(event) => {
                      const next = new Set(checked);
                      if (event.target.checked) next.add(account.accountId);
                      else next.delete(account.accountId);
                      setChecked(next);
                    }} />
                </label>
              ) : null}
              <div className="min-w-0 flex-1">
                <AccountListItem
                  account={account}
                  selected={account.accountId === selectedAccountId}
                  showAccountId={account.isEmailDuplicate === true}
                  showResetCreditBadge={showResetCreditBadges}
                  onSelect={onSelect}
                />
                {account.storedStatus && account.storedStatus !== account.status && (
                  <p className="px-2.5 pb-1 text-xs text-muted-foreground">
                    {t("accounts.issues.stored", { status: t(`common.status.${normalizeStatus(account.storedStatus)}`) })}
                  </p>
                )}
              </div>
            </div>
          ))
        )}
      {accounts.length > 0 ? (
        <p className="px-1 text-[11px] leading-snug text-muted-foreground/80">
          {t("accounts.list.statusEligibilityNote")}
        </p>
      ) : null}
      </div>

      <AddAccountDialog
        open={chooserOpen}
        onOpenChange={setChooserOpen}
        onImport={onOpenImport}
        onAddAccount={onOpenOauth}
        onAutologin={onOpenAutologin}
      />
    </div>
  );
}
