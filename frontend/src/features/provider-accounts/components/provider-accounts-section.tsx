import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Gift, KeyRound, Pause, Play, Plus, Smartphone, Trash2, Zap } from "lucide-react";

import { AlertMessage } from "@/components/alert-message";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { EmptyState } from "@/components/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useDialogState } from "@/hooks/use-dialog-state";
import { usePermission } from "@/features/auth/hooks/use-auth";
import { useAntigravityAccountActivation } from "@/features/provider-accounts/hooks/use-antigravity-actions";
import {
  useProviderAccountMutations,
  useProviderAccounts,
  useProviderActivations,
} from "@/features/provider-accounts/hooks/use-provider-accounts";
import {
  activationGroupKey,
  groupActivationsByAccount,
  type AccountActivationStates,
} from "@/features/provider-accounts/activations";
import {
  PROVIDER_ACCOUNT_PROVIDERS,
  PROVIDER_ACTIVATION_PROGRAMS,
  type ProviderAccount,
  type ProviderAccountState,
} from "@/features/provider-accounts/schemas";
import { getErrorMessageOrNull } from "@/utils/errors";
import { formatDateTimeInline } from "@/utils/formatters";

import { GrokDeviceAuthDialog } from "./grok-device-auth-dialog";
import { ProviderAccountOnboardDialog } from "./provider-account-onboard-dialog";
import { ProviderAccountPromoDialog } from "./provider-account-promo-dialog";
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

/**
 * Antigravity-only activation axis: badges for its two programs render on
 * Antigravity rows alone; every other provider surfaces none of them.
 */
const ANTIGRAVITY_PROVIDER_KEY = "antigravity";

function providerLabel(provider: string, t: ReturnType<typeof useTranslation>["t"]): string {
  const option = PROVIDER_ACCOUNT_PROVIDERS.find((item) => item.value === provider);
  return option ? t(option.labelKey) : provider;
}

function ProviderAccountRow({
  account,
  activations,
  canWrite,
  deleteBusy,
  stateBusy,
  activationBusy,
  promoDialogOpen,
  onDelete,
  onSetState,
  onActivate,
  onPromo,
}: {
  account: ProviderAccount;
  activations: AccountActivationStates | null;
  canWrite: boolean;
  deleteBusy: boolean;
  stateBusy: boolean;
  activationBusy: boolean;
  promoDialogOpen: boolean;
  onDelete: (target: DeleteTarget) => void;
  onSetState: (account: ProviderAccount, target: ProviderAccountState) => void;
  onActivate: (account: ProviderAccount) => void;
  onPromo: (account: ProviderAccount) => void;
}) {
  const { t } = useTranslation();
  const stateLabel = t(`providerAccounts.states.${account.state}`, { defaultValue: account.state });
  const lifecycleAction = LIFECYCLE_ACTIONS[account.state as ProviderAccountState];

  return (
    <TableRow data-testid="provider-account-row">
      <TableCell className="whitespace-nowrap font-medium">
        {providerLabel(account.provider, t)}
      </TableCell>
      <TableCell className="max-w-40 truncate">{account.displayName ?? "—"}</TableCell>
      <TableCell className="max-w-56 truncate">{account.email ?? "—"}</TableCell>
      <TableCell className="max-w-56 truncate font-mono text-xs">{account.accountKey}</TableCell>
      <TableCell>
        <Badge variant="outline">{stateLabel}</Badge>
        {account.state === "reauth_required" ? (
          <p
            data-testid="provider-account-reauth-hint"
            className="mt-1 max-w-56 text-xs text-muted-foreground"
          >
            {t("providerAccounts.reauthHint")}
          </p>
        ) : null}
        {account.provider === ANTIGRAVITY_PROVIDER_KEY && activations ? (
          <div data-testid="provider-account-activations" className="mt-1 flex flex-wrap gap-1">
            {PROVIDER_ACTIVATION_PROGRAMS.map((program) => {
              const activation = activations[program];
              if (!activation) {
                return null;
              }
              const programLabel = t(`providerAccounts.activations.program.${program}`, {
                defaultValue: program,
              });
              return (
                <Badge
                  key={program}
                  variant="outline"
                  data-testid={`provider-account-activation-${program}`}
                  title={programLabel}
                >
                  {programLabel}
                  {": "}
                  {t(`providerAccounts.activations.state.${activation.state}`, {
                    defaultValue: activation.state,
                  })}
                </Badge>
              );
            })}
          </div>
        ) : null}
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
        <div className="flex items-center justify-end gap-1">
          {account.provider === ANTIGRAVITY_PROVIDER_KEY ? (
            <>
              <Button
                variant="ghost"
                size="sm"
                data-testid="provider-account-activate-antigravity"
                disabled={!canWrite || activationBusy}
                onClick={() => onActivate(account)}
              >
                <Zap className="h-4 w-4" />
                {t("providerAccounts.actions.activateAntigravity")}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                data-testid="provider-account-promo-action"
                disabled={!canWrite || promoDialogOpen}
                onClick={() => onPromo(account)}
              >
                <Gift className="h-4 w-4" />
                {t("providerAccounts.actions.activatePromo")}
              </Button>
            </>
          ) : null}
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
      </TableCell>
    </TableRow>
  );
}

export function ProviderAccountsSection() {
  const { t } = useTranslation();
  const canRead = usePermission("conversations:read");
  const canWrite = usePermission("accounts:write");
  const [providerFilter, setProviderFilter] = useState<string>("all");
  const onboardDialog = useDialogState();
  const grokDeviceDialog = useDialogState();
  const deleteDialog = useDialogState<DeleteTarget>();
  const { onboardMutation, cursorOnboardMutation, deleteMutation, stateMutation } =
    useProviderAccountMutations();
  const activationMutation = useAntigravityAccountActivation();
  const promoDialog = useDialogState<{ accountKey: string }>();
  const grokDevice = useGrokDeviceAuth({ onSuccess: () => closeGrokDeviceDialog(false) });
  const query = useProviderAccounts(providerFilter === "all" ? null : providerFilter, canRead);
  const activationsQuery = useProviderActivations(canRead);
  const accounts = useMemo(() => query.data ?? [], [query.data]);
  const activationGroups = useMemo(
    () => groupActivationsByAccount(activationsQuery.data ?? []),
    [activationsQuery.data],
  );
  const hasAntigravityRows = useMemo(
    () => accounts.some((account) => account.provider === ANTIGRAVITY_PROVIDER_KEY),
    [accounts],
  );
  const error =
    getErrorMessageOrNull(query.error) ||
    getErrorMessageOrNull(deleteMutation.error) ||
    getErrorMessageOrNull(stateMutation.error) ||
    getErrorMessageOrNull(activationMutation.error);
  const pendingStateKey = stateMutation.isPending
    ? `${stateMutation.variables?.provider}:${stateMutation.variables?.accountKey}`
    : null;

  function closeGrokDeviceDialog(nextOpen: boolean) {
    grokDeviceDialog.onOpenChange(nextOpen);
    if (!nextOpen) {
      grokDevice.reset();
    }
  }

  if (!canRead) {
    return null;
  }

  return (
    <section
      data-testid="provider-accounts-section"
      aria-label={t("providerAccounts.title")}
      className="space-y-4 rounded-xl border bg-card p-3 sm:p-4"
    >
      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-1">
          <h2 className="text-lg font-semibold tracking-tight">{t("providerAccounts.title")}</h2>
          <p className="text-sm text-muted-foreground">{t("providerAccounts.description")}</p>
        </div>
        <div
          data-testid="provider-accounts-toolbar"
          className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center"
        >
          <Select value={providerFilter} onValueChange={setProviderFilter} disabled={query.isPending}>
            <SelectTrigger
              data-testid="provider-accounts-filter"
              aria-label={t("providerAccounts.filter.label")}
              className="w-full sm:w-44"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("providerAccounts.filter.all")}</SelectItem>
              {PROVIDER_ACCOUNT_PROVIDERS.map((provider) => (
                <SelectItem key={provider.value} value={provider.value}>
                  {t(provider.labelKey)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            data-testid="provider-accounts-add"
            onClick={() => onboardDialog.show()}
            disabled={!canWrite}
          >
            <Plus className="h-4 w-4" />
            {t("providerAccounts.actions.add")}
          </Button>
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
        </div>
      </div>

      {error ? <AlertMessage variant="error">{error}</AlertMessage> : null}

      {hasAntigravityRows && activationsQuery.isPending ? (
        <div
          data-testid="provider-accounts-activations-loading"
          className="flex items-center gap-2 text-xs text-muted-foreground"
        >
          <Skeleton className="h-3.5 w-3.5 rounded-full" />
          {t("providerAccounts.activations.loading")}
        </div>
      ) : null}
      {hasAntigravityRows && getErrorMessageOrNull(activationsQuery.error) ? (
        <AlertMessage variant="warning">
          <span data-testid="provider-accounts-activations-error">
            {t("providerAccounts.activations.error")}
          </span>
        </AlertMessage>
      ) : null}

      {query.isPending ? (
        <div data-testid="provider-accounts-loading" className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-2/3" />
        </div>
      ) : accounts.length === 0 ? (
        <EmptyState
          icon={KeyRound}
          title={t("providerAccounts.table.empty")}
          description={t("providerAccounts.table.emptyDescription")}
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
                  key={`${account.provider}:${account.accountKey}`}
                  account={account}
                  activations={
                    account.provider === ANTIGRAVITY_PROVIDER_KEY
                      ? (activationGroups.get(
                          activationGroupKey(account.provider, account.accountKey),
                        ) ?? null)
                      : null
                  }
                  canWrite={canWrite}
                  deleteBusy={deleteMutation.isPending}
                  stateBusy={pendingStateKey === `${account.provider}:${account.accountKey}`}
                  activationBusy={
                    activationMutation.isPending &&
                    activationMutation.variables === account.accountKey
                  }
                  promoDialogOpen={
                    promoDialog.open && promoDialog.data?.accountKey === account.accountKey
                  }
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
                  onActivate={(rowAccount) => {
                    void activationMutation
                      .mutateAsync(rowAccount.accountKey)
                      .catch(() => null);
                  }}
                  onPromo={(rowAccount) => {
                    promoDialog.show({ accountKey: rowAccount.accountKey });
                  }}
                />
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      <GrokDeviceAuthDialog
        open={grokDeviceDialog.open}
        state={grokDevice.state}
        onOpenChange={closeGrokDeviceDialog}
        onStart={grokDevice.start}
      />

      <ProviderAccountOnboardDialog
        open={onboardDialog.open}
        busy={onboardMutation.isPending || cursorOnboardMutation.isPending}
        error={
          getErrorMessageOrNull(onboardMutation.error) ??
          getErrorMessageOrNull(cursorOnboardMutation.error)
        }
        onOpenChange={onboardDialog.onOpenChange}
        onOnboard={(payload) => onboardMutation.mutateAsync(payload)}
        onCursorOnboard={(payload) => cursorOnboardMutation.mutateAsync(payload)}
      />

      <ProviderAccountPromoDialog
        key={promoDialog.data?.accountKey ?? "provider-account-promo"}
        open={promoDialog.open}
        accountKey={promoDialog.data?.accountKey ?? ""}
        onOpenChange={promoDialog.onOpenChange}
        onActivated={promoDialog.hide}
      />

      <ConfirmDialog
        open={deleteDialog.open}
        title={t("providerAccounts.deleteDialog.title")}
        description={t("providerAccounts.deleteDialog.description", {
          provider: deleteDialog.data?.provider ?? "",
          accountKey: deleteDialog.data?.accountKey ?? "",
        })}
        confirmLabel={t("providerAccounts.deleteDialog.confirm")}
        cancelLabel={t("common.cancel")}
        onOpenChange={deleteDialog.onOpenChange}
        onConfirm={() => {
          if (!deleteDialog.data) {
            return;
          }
          void deleteMutation.mutateAsync(deleteDialog.data).finally(() => deleteDialog.hide());
        }}
      />
    </section>
  );
}
