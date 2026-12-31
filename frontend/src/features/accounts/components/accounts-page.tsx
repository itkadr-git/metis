import { Suspense, lazy, useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { AlertMessage } from "@/components/alert-message";
import { LoadingOverlay } from "@/components/layout/loading-overlay";
import { Checkbox } from "@/components/ui/checkbox";
import { useDialogState } from "@/hooks/use-dialog-state";
import { AccountDetail } from "@/features/accounts/components/account-detail";
import { AccountTestDialog } from "@/features/accounts/components/account-test-dialog";
import { AccountRoutingObservation } from "@/features/accounts/components/account-routing-observation";
import { AccountList } from "@/features/accounts/components/account-list";
import { AccountsSkeleton } from "@/features/accounts/components/accounts-skeleton";
import { ImportDialog } from "@/features/accounts/components/import-dialog";
import { RedeemAllResetCreditsDialog } from "@/features/accounts/components/redeem-all-reset-credits-dialog";
import { ResetCreditConfirmDialog } from "@/features/accounts/components/reset-credit-confirm-dialog";
import { AuthExportDialog } from "@/features/accounts/components/auth-export-dialog";
import {
  useAccounts,
  useAccountUsageResetCredits,
} from "@/features/accounts/hooks/use-accounts";
import {
  ACCOUNT_SORT_OPTIONS,
  DEFAULT_ACCOUNT_SORT_MODE,
  sortAccountsForDisplay,
  type AccountSortMode,
} from "@/features/accounts/sorting";
import { getRedeemAllTargets, type RedeemAllTarget } from "@/features/accounts/redeem-all";
import { useOauth } from "@/features/accounts/hooks/use-oauth";
import { useSettings, useUpstreamProxyAdmin } from "@/features/settings/hooks/use-settings";
import { ROUTING_STRATEGY_LABEL_KEYS } from "@/features/settings/routing-labels";
import { normalizeStatus } from "@/utils/account-status";
import { useAccountQuotaDisplayStore } from "@/hooks/use-account-quota-display";
import type { AccountAuthExportResponse } from "@/features/accounts/schemas";
import { useAuthStore, usePermission } from "@/features/auth/hooks/use-auth";
import { getErrorMessageOrNull } from "@/utils/errors";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";

const OauthDialog = lazy(() =>
  import("@/features/accounts/components/oauth-dialog").then((m) => ({
    default: m.OauthDialog,
  })),
);

const AutologinDialog = lazy(() =>
  import("@/features/autologin/components/autologin-dialog").then((m) => ({
    default: m.AutologinDialog,
  })),
);

const ACCOUNT_SORT_STORAGE_KEY = "codex-lb-account-sort";

function readAccountSortMode(): AccountSortMode {
  try {
    const savedMode = localStorage.getItem(ACCOUNT_SORT_STORAGE_KEY);
    return ACCOUNT_SORT_OPTIONS.find((option) => option.value === savedMode)?.value ?? DEFAULT_ACCOUNT_SORT_MODE;
  } catch {
    return DEFAULT_ACCOUNT_SORT_MODE;
  }
}

export function AccountsPage() {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [accountSortMode, setAccountSortMode] = useState<AccountSortMode>(readAccountSortMode);
  const changeAccountSortMode = (mode: AccountSortMode) => {
    setAccountSortMode(mode);
    try {
      localStorage.setItem(ACCOUNT_SORT_STORAGE_KEY, mode);
    } catch {
      // Sorting still works when browser storage is unavailable.
    }
  };
  const [oauthAccountId, setOauthAccountId] = useState<string | null>(null);
  const {
    accountsQuery,
    importMutation,
    pauseMutation,
    resumeMutation,
    setAliasMutation,
    subscriptionInfoMutation,
    probeMutation,
    usageResetMutation,
    limitWarmupMutation,
    updateMutation,
    deleteMutation,
    routingPolicyMutation,
    exportAuthMutation,
    redeemAllResetCreditsMutation,
  } = useAccounts();
  const { settingsQuery } = useSettings();
  const canWrite = usePermission("accounts:write");
  const role = useAuthStore((state) => state.role);
  const canAutologin = canWrite && role === "admin";
  const autologinOpen = canAutologin && searchParams.get("autologin") === "1";
  const setAutologinOpen = (open: boolean) => {
    const nextSearchParams = new URLSearchParams(searchParams);
    if (open) {
      nextSearchParams.set("autologin", "1");
    } else {
      nextSearchParams.delete("autologin");
      if (nextSearchParams.get("group") === "email") nextSearchParams.delete("group");
      void accountsQuery.refetch();
    }
    setSearchParams(nextSearchParams, { replace: true });
  };
  // Upstream-proxy administration is an `ops:write` read on the backend; cached
  // data from an earlier admin session must not be rendered either.
  const canReadUpstreamProxy = usePermission("ops:write");
  const { upstreamProxyQuery, accountBindingMutation, testEndpointMutation } = useUpstreamProxyAdmin({
    enabled: canReadUpstreamProxy,
  });
  const oauth = useOauth();

  const importDialog = useDialogState();
  const oauthDialog = useDialogState();
  const deleteDialog = useDialogState<string>();
  type ResetCreditDialogTarget = { accountId: string; availableResetCredits: number };
  const resetCreditDialog = useDialogState<ResetCreditDialogTarget>();
  const redeemAllDialog = useDialogState<RedeemAllTarget[]>();
  const usageResetDialog = useDialogState<string>();
  const probeDialog = useDialogState<string>();
  const exportDialog = useDialogState<AccountAuthExportResponse>();
  const [deleteHistory, setDeleteHistory] = useState(false);

  const accounts = useMemo(
    () => accountsQuery.data ?? [],
    [accountsQuery.data],
  );
  const redeemAllTargets = useMemo(() => getRedeemAllTargets(accounts), [accounts]);
  const showResetCreditBadges = settingsQuery.data?.showResetCreditBadges ?? true;
  const showResetCreditExpiryBadge = settingsQuery.data?.showResetCreditExpiryBadge ?? true;
  const quotaDisplay = useAccountQuotaDisplayStore((s) => s.quotaDisplay);
  const sortedAccounts = useMemo(
    () => sortAccountsForDisplay(accounts, quotaDisplay, accountSortMode),
    [accounts, quotaDisplay, accountSortMode],
  );
  const selectedAccountId = searchParams.get("selected");

  const handleSelectAccount = useCallback(
    (accountId: string) => {
      const nextSearchParams = new URLSearchParams(searchParams);
      nextSearchParams.set("selected", accountId);
      setSearchParams(nextSearchParams);
    },
    [searchParams, setSearchParams],
  );

  const resolvedSelectedAccountId = useMemo(() => {
    if (accounts.length === 0) {
      return null;
    }
    if (
      selectedAccountId &&
      accounts.some((account) => account.accountId === selectedAccountId)
    ) {
      return selectedAccountId;
    }
    return sortedAccounts[0]?.accountId ?? null;
  }, [accounts, selectedAccountId, sortedAccounts]);

  const selectedAccount = useMemo(
    () =>
      resolvedSelectedAccountId
        ? (accounts.find(
            (account) => account.accountId === resolvedSelectedAccountId,
          ) ?? null)
        : null,
    [accounts, resolvedSelectedAccountId],
  );
  const resetCreditsQuery = useAccountUsageResetCredits(autologinOpen ? null : resolvedSelectedAccountId);
  const emailRecovery = autologinOpen && searchParams.get("group") === "email";
  const recoveryTarget = emailRecovery
    ? accounts.find((item) => item.accountId === (deleteDialog.data ?? oauthAccountId) && item.status === "reauth_required")
    : undefined;

  const mutationBusy =
    importMutation.isPending ||
    pauseMutation.isPending ||
    resumeMutation.isPending ||
    setAliasMutation.isPending ||
    subscriptionInfoMutation.isPending ||
    probeMutation.isPending ||
    usageResetMutation.isPending ||
    limitWarmupMutation.isPending ||
    deleteMutation.isPending ||
    routingPolicyMutation.isPending ||
    exportAuthMutation.isPending ||
    updateMutation.isPending ||
    accountBindingMutation.isPending ||
    testEndpointMutation.isPending;

  const mutationError =
    getErrorMessageOrNull(importMutation.error) ||
    getErrorMessageOrNull(pauseMutation.error) ||
    getErrorMessageOrNull(resumeMutation.error) ||
    getErrorMessageOrNull(setAliasMutation.error) ||
    getErrorMessageOrNull(probeMutation.error) ||
    getErrorMessageOrNull(usageResetMutation.error) ||
    getErrorMessageOrNull(limitWarmupMutation.error) ||
    getErrorMessageOrNull(deleteMutation.error) ||
    getErrorMessageOrNull(routingPolicyMutation.error) ||
    getErrorMessageOrNull(exportAuthMutation.error) ||
    getErrorMessageOrNull(updateMutation.error) ||
    getErrorMessageOrNull(settingsQuery.error) ||
    getErrorMessageOrNull(upstreamProxyQuery.error) ||
    getErrorMessageOrNull(accountBindingMutation.error) ||
    getErrorMessageOrNull(testEndpointMutation.error);

  return (
    <div className="animate-fade-in-up space-y-6">
      {/* Page header */}
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{t("accounts.page.title")}</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {t("accounts.page.subtitle")}
        </p>
      </div>

      {settingsQuery.data ? (
        <div className="space-y-1 rounded-lg border bg-muted/20 p-3 text-sm">
          <p className="font-medium">
            {t("accounts.routing.title")}: {settingsQuery.data.routingStrategy
              ? t(ROUTING_STRATEGY_LABEL_KEYS[settingsQuery.data.routingStrategy])
              : "—"}
            {selectedAccount && (
              <>
                {" · "}{t(`common.routingPolicies.${selectedAccount.routingPolicy === "burn_first" ? "burnFirst" : selectedAccount.routingPolicy ?? "normal"}`)}
                {" · "}{t(`common.status.${normalizeStatus(selectedAccount.status)}`)}
              </>
            )}
          </p>
          <p className="text-xs text-muted-foreground">{t("accounts.routing.description", {
            defaultValue: "Fill first concentrates traffic; burn first gives selected accounts priority; preserve holds capacity back. Sticky ownership, model/API-key restrictions, health and quota also affect selection. Pause stops new selection without deleting credentials. Inspect individual requests on Dashboard and soft mappings in Settings → Sticky sessions.",
          })}</p>
        </div>
      ) : null}

      {mutationError ? (
        <AlertMessage variant="error">{mutationError}</AlertMessage>
      ) : null}

      {!accountsQuery.data ? (
        <AccountsSkeleton />
      ) : (
        <div
          data-testid="accounts-layout"
          className="grid min-w-0 grid-cols-1 gap-4 lg:grid-cols-[minmax(18rem,22rem)_minmax(0,1fr)]"
        >
          <div
            data-testid="accounts-list-panel"
            className="min-w-0 min-h-0 self-start"
          >
            <div
              data-testid="accounts-list-card"
              className="flex min-h-0 min-w-0 flex-col rounded-xl border bg-card p-3 sm:p-4"
            >
              <AccountList
                accounts={accounts}
                selectedAccountId={resolvedSelectedAccountId}
                onSelect={handleSelectAccount}
                sortMode={accountSortMode}
                onSortModeChange={changeAccountSortMode}
                showResetCreditBadges={showResetCreditBadges}
                redeemAllAccountCount={redeemAllTargets.length}
                onRedeemAllResetCredits={() => redeemAllDialog.show(redeemAllTargets)}
                onOpenImport={() => importDialog.show()}
                onOpenOauth={() => {
                  setOauthAccountId(null);
                  oauthDialog.show();
                }}
                onOpenAutologin={canAutologin ? () => setAutologinOpen(true) : undefined}
                readOnly={!canWrite}
              />
            </div>
          </div>

          <AccountDetail
            account={selectedAccount}
            showAccountId={selectedAccount?.isEmailDuplicate === true}
            busy={mutationBusy}
            readOnly={!canWrite}
            onPause={(accountId) => void pauseMutation.mutateAsync(accountId)}
            onResume={(accountId) => void resumeMutation.mutateAsync(accountId)}
            onProbe={(accountId) => probeDialog.show(accountId)}
            onResetUsage={(accountId) => usageResetDialog.show(accountId)}
            onSetSubscriptionInfo={(accountId, payload) => subscriptionInfoMutation.mutateAsync({ accountId, payload })}
            onSetAlias={(accountId, alias) =>
              setAliasMutation.mutateAsync({ accountId, alias })
            }
            onDelete={(accountId) => deleteDialog.show(accountId)}
            onReauth={() => {
              setOauthAccountId(selectedAccount?.accountId ?? null);
              oauthDialog.show();
            }}
            onExportAuth={(accountId) => {
              void exportAuthMutation
                .mutateAsync(accountId)
                .then((result) => exportDialog.show(result))
                .catch(() => null);
            }}
            onResetCredit={(accountId) => {
              const account = accountsQuery.data?.find((item) => item.accountId === accountId);
              resetCreditDialog.show({
                accountId,
                availableResetCredits: account?.availableResetCredits ?? 0,
              });
            }}
            showResetCreditExpiryBadge={showResetCreditExpiryBadge}
            onLimitWarmupChange={(accountId, enabled) =>
              void limitWarmupMutation.mutateAsync({ accountId, enabled })
            }
            onRoutingPolicyChange={(accountId, routingPolicy) =>
              void routingPolicyMutation.mutateAsync({
                accountId,
                routingPolicy,
              })
            }
            onSecurityWorkAuthorizedChange={(accountId, enabled) =>
              void updateMutation.mutateAsync({
                accountId,
                securityWorkAuthorized: enabled,
              })
            }
            upstreamProxyAdmin={canReadUpstreamProxy ? (upstreamProxyQuery.data ?? null) : null}
            onProxyBindingSave={(accountId, payload) =>
              accountBindingMutation.mutateAsync({ accountId, payload })
            }
            onProxyEndpointTest={(endpointId) => testEndpointMutation.mutateAsync(endpointId)}
            resetCredits={resetCreditsQuery.data?.rateLimitResetCredits ?? null}
            resetCreditsLoading={resetCreditsQuery.isFetching}
            resetCreditsUnavailable={!!resetCreditsQuery.error}
          />
        </div>
      )}

      {selectedAccount && canWrite ? <AccountRoutingObservation key={`routing-${selectedAccount.accountId}`} accountId={selectedAccount.accountId} /> : null}

      <ProviderAccountsSection />

      <AccountTestDialog
        key={probeDialog.data ?? "account-test"}
        open={probeDialog.open}
        onOpenChange={probeDialog.onOpenChange}
        accountName={accounts.find((item) => item.accountId === probeDialog.data)?.displayName ?? ""}
        busy={probeMutation.isPending}
        onRun={(model) => probeMutation.mutateAsync({ accountId: probeDialog.data!, model, mode: "completion" })}
      />

      <ImportDialog
        open={importDialog.open}
        busy={importMutation.isPending}
        error={getErrorMessageOrNull(importMutation.error)}
        onOpenChange={importDialog.onOpenChange}
        onImport={async (file) => {
          await importMutation.mutateAsync(file);
        }}
      />

      <Suspense fallback={null}>
        <OauthDialog
          open={oauthDialog.open}
          recoveryEmail={recoveryTarget?.email}
          state={oauth.state}
          onOpenChange={(open) => {
            oauthDialog.onOpenChange(open);
            if (!open) {
              setOauthAccountId(null);
            }
          }}
          onStart={async (method) => {
            if (emailRecovery && !recoveryTarget) {
              oauthDialog.hide();
              setOauthAccountId(null);
              void accountsQuery.refetch();
              return;
            }
            await oauth.start(method, oauthAccountId ?? undefined);
          }}
          onComplete={async () => {
            await accountsQuery.refetch();
          }}
          onManualCallback={async (callbackUrl) => {
            await oauth.manualCallback(callbackUrl);
          }}
          onReset={oauth.reset}
        />
        {autologinOpen && !oauthDialog.open && !deleteDialog.open ? (
          <AutologinDialog
            open
            onOpenChange={setAutologinOpen}
            emailGroup={searchParams.get("group") === "email"}
            onRecover={(accountId, action) => {
              const next = new URLSearchParams(searchParams);
              next.set("group", "email");
              setSearchParams(next, { replace: true });
              if (action === "reauth") {
                setOauthAccountId(accountId);
                oauthDialog.show();
              } else {
                setDeleteHistory(false);
                deleteDialog.show(accountId);
              }
            }}
          />
        ) : null}
      </Suspense>

      <AuthExportDialog
        open={exportDialog.open}
        exportData={exportDialog.data}
        onOpenChange={exportDialog.onOpenChange}
      />

      {resetCreditDialog.data ? (
        <ResetCreditConfirmDialog
          open={resetCreditDialog.open}
          accountId={resetCreditDialog.data.accountId}
          summaryAvailableCount={resetCreditDialog.data.availableResetCredits}
          onOpenChange={resetCreditDialog.onOpenChange}
        />
      ) : null}

      {redeemAllDialog.data ? (
        <RedeemAllResetCreditsDialog
          open={redeemAllDialog.open}
          targets={redeemAllDialog.data}
          redeemAllMutation={redeemAllResetCreditsMutation}
          onOpenChange={redeemAllDialog.onOpenChange}
        />
      ) : null}

      <ConfirmDialog
        open={deleteDialog.open}
        title={t("accounts.deleteDialog.title")}
        description={emailRecovery && !recoveryTarget ? t("autologin.emailGroup.changed") : t("accounts.deleteDialog.description")}
        confirmDisabled={deleteMutation.isPending || (emailRecovery && !recoveryTarget)}
        confirmLabel={t("common.actions.delete")}
        cancelLabel={t("common.cancel")}
        onOpenChange={(open) => {
          deleteDialog.onOpenChange(open);
          if (!open) setDeleteHistory(false);
        }}
        onConfirm={() => {
          if (!deleteDialog.data || (emailRecovery && !recoveryTarget)) {
            return;
          }
          void deleteMutation
            .mutateAsync({
              accountId: deleteDialog.data, deleteHistory: !emailRecovery && deleteHistory,
              ...(emailRecovery ? { expectedStatus: "reauth_required" } : {}),
            })
            .catch(() => undefined)
            .finally(() => {
              deleteDialog.hide();
              setDeleteHistory(false);
            });
        }}
      >
        {emailRecovery ? (
          <p className="break-all text-sm font-medium">{recoveryTarget?.email}</p>
        ) : (
          <div className="flex items-center gap-2">
            <Checkbox
              id="delete-history"
              checked={deleteHistory}
              onCheckedChange={(checked) => setDeleteHistory(checked === true)}
            />
            <label
              htmlFor="delete-history"
              className="text-sm text-muted-foreground cursor-pointer"
            >
              {t("accounts.deleteDialog.deleteHistory")}
            </label>
          </div>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={usageResetDialog.open}
        title={t("accounts.usageResetDialog.title")}
        description={t("accounts.usageResetDialog.description")}
        confirmLabel={t("common.actions.reset")}
        cancelLabel={t("common.cancel")}
        onOpenChange={usageResetDialog.onOpenChange}
        onConfirm={() => {
          if (!usageResetDialog.data) {
            return;
          }
          void usageResetMutation
            .mutateAsync({ accountId: usageResetDialog.data })
            .finally(() => {
              usageResetDialog.hide();
            });
        }}
      />

      <LoadingOverlay
        visible={!!accountsQuery.data && mutationBusy}
        label={t("accounts.page.updating")}
      />
    </div>
  );
}
