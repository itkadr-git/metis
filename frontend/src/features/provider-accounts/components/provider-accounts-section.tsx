import { useEffect, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { KeyRound, Pause, Play, Plus, Smartphone, Trash2 } from "lucide-react";

import { AlertMessage } from "@/components/alert-message";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { CopyButton } from "@/components/copy-button";
import { EmptyState } from "@/components/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useDialogState } from "@/hooks/use-dialog-state";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import type { GeminiRenewal } from "@/features/provider-accounts/gemini-browser-api";
import { canManageGrokAccess } from "@/features/provider-accounts/grok-access";
import { useProviderAccountMutations } from "@/features/provider-accounts/hooks/use-provider-accounts";
import { type ProviderInventory, useProviderInventory } from "@/features/provider-accounts/hooks/use-provider-inventory";
import {
  CURSOR_PROVIDER_KEY,
  PROVIDER_ACCOUNT_PROVIDERS,
  GROK_PROVIDER_KEY,
  grokProgress,
  visibleGeminiSetup,
  geminiRenewalTarget,
  type ProviderAccount,
  type ProviderAccountState,
} from "@/features/provider-accounts/schemas";
import { getErrorMessageOrNull } from "@/utils/errors";
import { formatDateTimeInline } from "@/utils/formatters";

import { CursorSourceSetupSummary } from "./cursor-source-setup-summary";
import { GeminiOnboardForm } from "./gemini-onboard-form";
import { GeminiCatalogControl } from "./gemini-catalog-dialog";
import { GeminiRefreshControl } from "./gemini-refresh-control";
import { GrokAccessDialog } from "./grok-access-dialog";
import { GrokDeviceAuthDialog } from "./grok-device-auth-dialog";
import { GrokSourceSetupControls } from "./grok-source-setup-controls";
import { ProviderAccountOnboardDialog } from "./provider-account-onboard-dialog";
import { useGrokDeviceAuth } from "@/features/provider-accounts/hooks/use-grok-device-auth";

type DeleteTarget = { provider: string; accountKey: string };

/**
 * Operator-facing subset of the declared lifecycle graph: an `active` account
 * may be paused, and a `paused` or `reauth_required` account may be resumed.
 * `banned` and `retired` rows render no recovery control here, and an unknown
 * state falls through to no control at all.
 */
const LIFECYCLE_ACTIONS: Partial<
  Record<ProviderAccountState, { target: ProviderAccountState; labelKey: string; Icon: typeof Pause }>
> = {
  active: { target: "paused", labelKey: "providerAccounts.actions.pause", Icon: Pause },
  paused: { target: "active", labelKey: "providerAccounts.actions.resume", Icon: Play },
  reauth_required: { target: "active", labelKey: "providerAccounts.actions.resume", Icon: Play },
};

function providerLabel(provider: string, t: ReturnType<typeof useTranslation>["t"]): string {
  const option = PROVIDER_ACCOUNT_PROVIDERS.find((item) => item.value === provider);
  return option ? t(option.labelKey) : provider;
}

function GeminiSetupSummary({ account, authorized, onRenew }: {
  account: ProviderAccount;
  authorized: boolean;
  onRenew: (target: GeminiRenewal) => void;
}) {
  const { t } = useTranslation();
  const setup = visibleGeminiSetup(account, authorized);
  if (!setup) return null;
  const target = geminiRenewalTarget(account, setup);
  return (
    <div className="mt-1 w-56 space-y-1 text-xs whitespace-normal [overflow-wrap:anywhere]">
      <p className="font-medium">{setup.label} · {t(setup.billing === "paid_api" ? "providerAccounts.gemini.paid" : "providerAccounts.gemini.free")}</p>
      {setup.status === "project_denied" || setup.status === "grant_rejected" ? (
        <p className="text-amber-800 dark:text-amber-300">
          {t(setup.status === "project_denied" ? "providerAccounts.gemini.projectDenied" : "providerAccounts.gemini.grantRejected")}
        </p>
      ) : <p>{t(`providerAccounts.geminiSetup.${setup.status}`)}</p>}
      {target && (
        <Button type="button" size="sm" variant="outline" className="h-auto min-h-9 max-w-full whitespace-normal"
          onClick={() => onRenew(target)}>{t("providerAccounts.gemini.reconnect")}</Button>
      )}
      {setup.status === "configured" && (
        <>
          <ul className="max-h-32 overflow-y-auto font-mono">
            {setup.models.map((name) => <li key={name}>{name}</li>)}
          </ul>
          <p className="text-muted-foreground">{t("providerAccounts.gemini.next")}</p>
          <GeminiCatalogControl account={account} setup={setup} />
        </>
      )}
      {setup.refreshRef && account.state === "active" && location.protocol === "https:" && (
        <GeminiRefreshControl key={account.lastRefresh} accountKey={account.accountKey}
          refreshRef={setup.refreshRef} projectDenied={setup.status === "project_denied"} />
      )}
    </div>
  );
}

function ProviderAccountRow({
  account,
  showGeminiSetup,
  canWrite,
  deleteBusy,
  stateBusy,
  onRenew,
  onDelete,
  onSetState,
  onReviewGrokAccess,
}: {
  account: ProviderAccount;
  showGeminiSetup: boolean;
  canWrite: boolean;
  deleteBusy: boolean;
  stateBusy: boolean;
  onRenew: (target: GeminiRenewal) => void;
  onDelete: (target: DeleteTarget) => void;
  onSetState: (account: ProviderAccount, target: ProviderAccountState) => void;
  onReviewGrokAccess?: (accountKey: string) => void;
}) {
  const { t } = useTranslation();
  const stateLabel = t(`providerAccounts.states.${account.state}`, { defaultValue: account.state });
  const isGrok = account.provider === GROK_PROVIDER_KEY;
  const isCursor = account.provider === CURSOR_PROVIDER_KEY;
  const provider = providerLabel(account.provider, t);
  const lifecycleAction = Object.hasOwn(LIFECYCLE_ACTIONS, account.state)
    ? LIFECYCLE_ACTIONS[account.state as ProviderAccountState]
    : undefined;

  return (
    <TableRow data-testid="provider-account-row">
      <TableCell className="whitespace-nowrap font-medium">
        {provider}
        {canWrite && (isGrok || isCursor) && account.providerAccountRef ? (
          <div className="mt-1 flex items-center gap-1">
            <span data-testid="provider-account-ref" className="font-mono text-xs" title={t("common.providerAccountRef.label", { provider })}>
              {account.providerAccountRef.slice(0, 8)}…
            </span>
            <CopyButton value={account.providerAccountRef} label={t("common.providerAccountRef.copy", { provider })} iconOnly />
          </div>
        ) : null}
      </TableCell>
      <TableCell className="max-w-40 truncate">{account.displayName ?? "—"}</TableCell>
      <TableCell className="max-w-56 truncate">{account.email ?? "—"}</TableCell>
      <TableCell className="max-w-56 truncate font-mono text-xs">{account.accountKey}</TableCell>
      <TableCell>
        <Badge variant="outline">{stateLabel}</Badge>
        <GeminiSetupSummary account={account} authorized={showGeminiSetup} onRenew={onRenew} />
        {isGrok && account.state === "reauth_required" ? (
          <p
            data-testid="provider-account-reauth-hint"
            className="mt-1 max-w-56 text-xs text-muted-foreground"
          >
            {t("providerAccounts.reauthHint")}
          </p>
        ) : null}
        {isGrok && account.sourceSetup ? (
          <GrokSourceSetupControls
            accountKey={account.accountKey}
            setup={account.sourceSetup}
            canSync={canWrite && account.state === "active"}
            stateBusy={stateBusy}
            onReviewAccess={onReviewGrokAccess}
          />
        ) : null}
        {isCursor && (
          <div className="mt-1 w-56 text-xs">
            <CursorSourceSetupSummary setup={account.sourceSetup} />
          </div>
        )}
      </TableCell>
      <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
        {formatDateTimeInline(account.lastRefresh)}
      </TableCell>
      <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
        {formatDateTimeInline(account.createdAt)}
      </TableCell>
      <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
        {formatDateTimeInline(account.updatedAt)}
      </TableCell>
      <TableCell className="text-right">
        {isGrok || (isCursor && account.sourceSetup) ? (
          <div className="flex items-center justify-end gap-1">
            {lifecycleAction ? (
              <Button
                variant="ghost"
                size="sm"
                data-testid="provider-account-state-action"
                disabled={!canWrite || stateBusy}
                onClick={() => onSetState(account, lifecycleAction.target)}
              >
                <lifecycleAction.Icon className="h-4 w-4" />
                {t(lifecycleAction.labelKey)}
              </Button>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              disabled={!canWrite || deleteBusy}
              onClick={() => onDelete({ provider: account.provider, accountKey: account.accountKey })}
            >
              <Trash2 className="h-4 w-4" />
              {t("providerAccounts.delete")}
            </Button>
          </div>
        ) : null}
      </TableCell>
    </TableRow>
  );
}

type SectionProps = {
  inventory: ProviderInventory;
  provider?: string;
  issueFiltered?: boolean;
  search?: string;
  distinguishWeb?: boolean;
};

export function ProviderAccountsSection({ provider }: { provider?: string }) {
  const inventory = useProviderInventory();
  return <ProviderAccountRows key={provider} inventory={inventory} provider={provider} />;
}

export function ProviderAccountRows({
  inventory, provider = "all", search = "", issueFiltered = false, distinguishWeb = false,
}: SectionProps) {
  const { t } = useTranslation();
  const { canRead, canWrite, geminiOperatorId, offersOnboarding } = inventory;
  const all = provider === "all";
  const label = distinguishWeb && provider === "gemini" ? "Gemini API" : providerLabel(provider, t);
  const canAdd = all || offersOnboarding(provider);
  const needle = search.trim().toLowerCase();
  const group = useMemo(() => (inventory.accounts ?? []).filter((row) => all || row.provider === provider),
    [inventory.accounts, all, provider]);
  const accounts = group.filter((row) => !needle || [row.email, row.displayName, row.accountKey,
    canWrite ? row.providerAccountRef : null].some((value) => value?.toLowerCase().includes(needle)));
  const renewal = useDialogState<{ operatorId: string; target: GeminiRenewal }>();
  const operatorId = canWrite ? geminiOperatorId : null;
  const closeRenewal = renewal.hide;
  useEffect(() => { closeRenewal(); }, [operatorId, closeRenewal]);
  const onboardDialog = useDialogState();
  const grokDeviceDialog = useDialogState();
  const deleteDialog = useDialogState<DeleteTarget>();
  const { onboardMutation, deleteMutation, stateMutation } =
    useProviderAccountMutations();
  const grokAccessDialog = useDialogState<{ accountKey: string }>();
  const canReviewGrokAccess = useAuthStore(canManageGrokAccess);
  const reviewGrokAccess = (accountKey: string) => grokAccessDialog.show({ accountKey });
  const grokDevice = useGrokDeviceAuth({
    onSuccess: (accountKey) => {
      closeGrokDeviceDialog(false);
      if (accountKey) reviewGrokAccess(accountKey);
    },
  });
  const title = all ? t("providerAccounts.title") : t("accounts.inventory.selected", { provider: label });
  const error =
    getErrorMessageOrNull(deleteMutation.error) ||
    getErrorMessageOrNull(stateMutation.error);
  const pendingStateKey = stateMutation.isPending
    ? `${stateMutation.variables?.provider}:${stateMutation.variables?.accountKey}`
    : null;

  function closeGrokDeviceDialog(nextOpen: boolean) {
    grokDeviceDialog.onOpenChange(nextOpen);
    if (!nextOpen) {
      grokDevice.reset();
    }
  }

  if (!canRead || (all && !issueFiltered && needle && inventory.accounts && !accounts.length)) {
    return null;
  }

  if (inventory.error) {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-4">
        <AlertMessage variant="error">{t("accounts.inventory.failed")}</AlertMessage>
        <span className="text-sm text-muted-foreground">{getErrorMessageOrNull(inventory.error)}</span>
        <Button size="sm" variant="outline" onClick={() => void inventory.refetch()}>{t("common.actions.retry")}</Button>
      </div>
    );
  }

  const searching = !!needle && group.length > 0;
  const showGrokProgress = accounts.some(grokProgress);
  const showGrokDevice = provider === GROK_PROVIDER_KEY
    || (all && (!issueFiltered || accounts.some((row) => row.provider === GROK_PROVIDER_KEY)));
  return (
    <section
      data-testid="provider-accounts-section"
      aria-label={title}
      className="min-w-0 space-y-4 rounded-xl border bg-card p-3 sm:p-4"
    >
      <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-1 sm:flex-[1_1_20rem]">
          <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
          {all && !needle && !issueFiltered && <p className="text-sm text-muted-foreground">
            {t(geminiOperatorId ? "providerAccounts.gemini.description" : "providerAccounts.description")}
          </p>}
          {inventory.accounts && !canAdd && (
            <p className="text-sm text-muted-foreground">{t("accounts.inventory.unavailable", { provider: label })}</p>
          )}
          {searching && <p className="text-sm text-muted-foreground">
            {t("accounts.inventory.match", { found: accounts.length, total: group.length })}
          </p>}
        </div>
        <div
          data-testid="provider-accounts-toolbar"
          className="flex min-w-0 max-w-full flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center [&_button]:h-auto [&_button]:min-h-9 [&_button]:whitespace-normal"
        >
          {showGrokProgress && (
            <Button size="sm" variant="outline" onClick={() => void inventory.refetch()}>
              {t("providerAccounts.grokSetup.recovery.refresh")}
            </Button>
          )}
          {canAdd && (!issueFiltered || !all) && (
            <Button
              data-testid="provider-accounts-add"
              onClick={() => onboardDialog.show()}
              disabled={!canWrite}
            >
              <Plus className="h-4 w-4" />
              {all ? t("providerAccounts.actions.add") : t("accounts.inventory.add", { provider: label })}
            </Button>
          )}
          {showGrokDevice && (
            <Button
              data-testid="provider-accounts-grok-device"
              variant="outline"
              onClick={() => {
                grokDevice.reset();
                grokDeviceDialog.show();
              }}
              disabled={!canWrite}
            >
              <Smartphone className="h-4 w-4" />
              {t("providerAccounts.grokDevice.action")}
            </Button>
          )}
        </div>
      </div>

      {error ? <AlertMessage variant="error">{error}</AlertMessage> : null}

      {!inventory.accounts ? (
        <div data-testid="provider-accounts-loading" className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-2/3" />
        </div>
      ) : distinguishWeb && provider === "gemini" && !accounts.length ? (
        <p className="text-sm text-muted-foreground">
          {searching ? t("accounts.list.noMatches") : t("accounts.inventory.empty", { provider: label })}
        </p>
      ) : searching && !accounts.length ? (
        <EmptyState icon={KeyRound} title={t("accounts.list.noMatches")} />
      ) : !accounts.length ? (
        <EmptyState
          icon={KeyRound}
          title={all ? t("providerAccounts.table.empty") : t("accounts.inventory.empty", { provider: label })}
          description={all && !needle && canWrite
            ? t(geminiOperatorId ? "providerAccounts.gemini.empty" : "providerAccounts.table.emptyDescription")
            : undefined}
        />
      ) : (
        <div data-testid="provider-accounts-table-wrapper" className="min-w-0 overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("providerAccounts.table.provider")}</TableHead>
                <TableHead>{t("providerAccounts.table.displayName")}</TableHead>
                <TableHead>{t("providerAccounts.table.email")}</TableHead>
                <TableHead>{t("providerAccounts.table.accountKey")}</TableHead>
                <TableHead>{t("providerAccounts.table.state")}</TableHead>
                <TableHead>{t("providerAccounts.table.lastRefresh")}</TableHead>
                <TableHead>{t("providerAccounts.table.createdAt")}</TableHead>
                <TableHead>{t("providerAccounts.table.updatedAt")}</TableHead>
                <TableHead className="text-right">{t("providerAccounts.table.actions")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {accounts.map((account) => (
                <ProviderAccountRow
                  key={`${account.provider}:${account.accountKey}:${account.provider === "gemini" ? operatorId : ""}`}
                  account={account}
                  showGeminiSetup={Boolean(operatorId)}
                  onRenew={(target) => { if (operatorId) renewal.show({ operatorId, target }); }}
                  canWrite={canWrite}
                  onReviewGrokAccess={canReviewGrokAccess ? reviewGrokAccess : undefined}
                  deleteBusy={deleteMutation.isPending}
                  stateBusy={pendingStateKey === `${account.provider}:${account.accountKey}`}
                  onDelete={(target) => deleteDialog.show(target)}
                  onSetState={(rowAccount, target) => {
                    void stateMutation
                      .mutateAsync({
                        provider: rowAccount.provider,
                        accountKey: rowAccount.accountKey,
                        state: target,
                      })
                      .catch(() => null);
                  }}
                />
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      {operatorId && renewal.data?.operatorId === operatorId && (
        <Dialog open onOpenChange={renewal.onOpenChange}>
          <DialogContent className="max-h-[calc(100dvh-2rem)] grid-cols-[minmax(0,1fr)] overflow-y-auto p-4 text-sm [overflow-wrap:anywhere] sm:p-6">
            <DialogHeader className="text-left">
              <DialogTitle className="pr-8">{t("providerAccounts.gemini.reconnect")}</DialogTitle>
              <DialogDescription>{t("providerAccounts.gemini.reconnectDescription")}</DialogDescription>
            </DialogHeader>
            <GeminiOnboardForm renewal={renewal.data.target} onDone={closeRenewal} />
          </DialogContent>
        </Dialog>
      )}

      <GrokDeviceAuthDialog
        open={canWrite && grokDeviceDialog.open}
        state={grokDevice.state}
        onOpenChange={closeGrokDeviceDialog}
        onStart={grokDevice.start}
      />

      {grokAccessDialog.data && (
        <GrokAccessDialog
          key={grokAccessDialog.data.accountKey}
          accountKey={grokAccessDialog.data.accountKey}
          canManage={canReviewGrokAccess}
          canSync={canWrite}
          onClose={grokAccessDialog.hide}
        />
      )}

      {canWrite && canAdd && onboardDialog.open && (
        <ProviderAccountOnboardDialog
          initialProvider={all ? undefined : provider}
          geminiOperatorId={geminiOperatorId}
          open
          busy={onboardMutation.isPending}
          error={getErrorMessageOrNull(onboardMutation.error)}
          onOpenChange={onboardDialog.onOpenChange}
          onOnboard={onboardMutation.mutateAsync}
          onReset={onboardMutation.reset}
        />
      )}

      <ConfirmDialog
        open={canWrite && deleteDialog.open}
        title={t("providerAccounts.deleteDialog.title")}
        description={t("providerAccounts.deleteDialog.description", {
          provider: deleteDialog.data?.provider ?? "",
          accountKey: deleteDialog.data?.accountKey ?? "",
        })}
        confirmLabel={t("providerAccounts.deleteDialog.confirm")}
        cancelLabel={t("common.cancel")}
        onOpenChange={deleteDialog.onOpenChange}
        onConfirm={() => {
          if (!canWrite || !deleteDialog.data) {
            return;
          }
          void deleteMutation.mutateAsync(deleteDialog.data).finally(() => deleteDialog.hide());
        }}
      />
    </section>
  );
}
