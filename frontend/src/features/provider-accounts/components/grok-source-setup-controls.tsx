import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { canReviewGrokCatalog, isConfiguredGrokSource } from "@/features/provider-accounts/grok-access";
import type { GrokSourceSetup } from "@/features/provider-accounts/schemas";
import { formatDateTimeInline, formatPercentNullable } from "@/utils/formatters";

import { GrokCatalogReviewDialog } from "./grok-catalog-review-dialog";

export function GrokSourceSetupControls({
  accountKey,
  setup,
  canSync,
  stateBusy,
  onReviewAccess,
}: {
  accountKey: string;
  setup: GrokSourceSetup;
  canSync: boolean;
  stateBusy: boolean;
  onReviewAccess?: (accountKey: string) => void;
}) {
  const { t } = useTranslation();
  const permitted = useAuthStore(canReviewGrokCatalog);
  const { status, accessRecovery, retryNotBefore } = setup;
  const pending = status === "syncing" && (accessRecovery === "renewing" || accessRecovery === "retry");
  const terminal = status === "reauth_required" && (accessRecovery === "unconfirmed" || accessRecovery === "exhausted" || accessRecovery === "rejected");

  return (
    <div data-testid="grok-source-setup" className="mt-1 min-w-48 max-w-64 space-y-1 whitespace-normal [overflow-wrap:anywhere]">
      <div role="status" className="space-y-1">
        <Badge variant="secondary" className="max-w-full rounded-md whitespace-normal">
          {pending || terminal
            ? t(`providerAccounts.grokSetup.recovery.${accessRecovery}`)
            : t(`providerAccounts.grokSetup.status.${status}`)}
        </Badge>
        {pending && accessRecovery === "retry" && retryNotBefore && (
          <p className="text-xs text-muted-foreground">
            {t("providerAccounts.grokSetup.recovery.earliest")}{" "}
            <time dateTime={retryNotBefore} data-testid="grok-retry-time">{formatDateTimeInline(retryNotBefore)}</time>
          </p>
        )}
        {status === "reauth_required" && permitted && (
          <p className="text-xs text-muted-foreground">{t("providerAccounts.grokSetup.recovery.signIn")}</p>
        )}
        {status === "configured" ? (
          <>
            {setup.models.length ? (
              <ul className="break-all font-mono text-xs" aria-label={t("providerAccounts.grokSetup.models")}>
                {setup.models.map((model) => <li key={model}>{model}</li>)}
              </ul>
            ) : null}
            <p className="text-xs text-muted-foreground">{t("providerAccounts.grokSetup.assignKey")}</p>
          </>
        ) : null}
        {setup.billing ? (
          <div data-testid="grok-billing-observation" className="space-y-0.5 text-xs text-muted-foreground">
            <p>{t("providerAccounts.grokSetup.billing.plan", {
              plan: setup.billing.plan ?? t("providerAccounts.grokSetup.billing.unknown"),
            })}</p>
            {setup.billing.usagePercent !== null && setup.billing.usagePercent !== undefined ? (
              <p>{t("providerAccounts.grokSetup.billing.weekly", {
                value: formatPercentNullable(setup.billing.usagePercent, 1),
              })}</p>
            ) : null}
            {setup.billing.usedPercent !== null && setup.billing.usedPercent !== undefined ? (
              <p>{t("providerAccounts.grokSetup.billing.monthly", {
                value: formatPercentNullable(setup.billing.usedPercent, 1),
              })}</p>
            ) : null}
            {setup.billing.partial ? (
              <p>{t("providerAccounts.grokSetup.billing.partial", {
                windows: setup.billing.failedWindows.join(", "),
              })}</p>
            ) : null}
          </div>
        ) : null}
      </div>
      {canSync && permitted && status !== "syncing" && status !== "reauth_required" && (
        <div className="flex flex-wrap gap-1">
          {onReviewAccess && isConfiguredGrokSource(setup) && (
            <Button
              type="button"
              size="sm"
              className="h-auto min-h-8 max-w-full whitespace-normal"
              disabled={stateBusy}
              onClick={() => onReviewAccess(accountKey)}
            >
              {t("providerAccounts.grokAccess.action")}
            </Button>
          )}
          <ReviewAction key={accountKey} accountKey={accountKey} status={status} busy={stateBusy} />
        </div>
      )}
    </div>
  );
}

function ReviewAction({ accountKey, status, busy }: {
  accountKey: string;
  status: GrokSourceSetup["status"];
  busy: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const retry = !["configured", "not_synced", "syncing"].includes(status);
  return (
    <>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-auto min-h-8 max-w-full whitespace-normal"
        disabled={open || busy}
        onClick={() => setOpen(true)}
      >
        {t(retry ? "providerAccounts.grokSetup.retry" : "providerAccounts.grokSetup.sync")}
      </Button>
      {open && <GrokCatalogReviewDialog accountKey={accountKey} busy={busy} onClose={() => setOpen(false)} />}
    </>
  );
}
