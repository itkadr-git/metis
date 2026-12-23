import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { canReviewGrokCatalog } from "@/features/provider-accounts/grok-access";
import { useGrokCatalogApply, useGrokCatalogPreview } from "@/features/provider-accounts/hooks/use-provider-accounts";
import type { GrokCatalogPreview } from "@/features/provider-accounts/schemas";
import { ApiError } from "@/lib/api-client";

type ReviewProps = { accountKey: string; busy: boolean; onClose: () => void };

const statusLabels = {
  source_missing: "providerAccounts.grokReview.missing",
  source_invalid: "providerAccounts.grokReview.invalid",
  source_disabled: "providerAccounts.grokSetup.status.source_disabled",
  model_conflict: "providerAccounts.grokReview.conflict",
  account_inactive: "providerAccounts.grokSetup.status.account_inactive",
  reauth_required: "providerAccounts.grokSetup.status.reauth_required",
  catalog_unavailable: "providerAccounts.grokSetup.status.catalog_unavailable",
  syncing: "providerAccounts.grokSetup.status.syncing",
  superseded: "providerAccounts.grokReview.stale",
  setup_failed: "providerAccounts.grokSetup.status.setup_failed",
} as const;

const groups = [
  ["conflicts", "conflicts"],
  ["addedModels", "added"],
  ["retainedModels", "retained"],
  ["disabledModels", "disabled"],
  ["unconfirmedModels", "unconfirmed"],
] as const;

function applyErrorLabel(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409 && error.code === "grok_preview_changed") return "providerAccounts.grokReview.stale";
    if (error.status === 502 && (error.code === "reauth_required" || error.code === "catalog_unavailable")) {
      return statusLabels[error.code];
    }
  }
  return "providerAccounts.grokReview.uncertain";
}

function SourceComparison({ plan, disabled, onSelect }: {
  plan: GrokCatalogPreview;
  disabled: boolean;
  onSelect: (id: string) => void;
}) {
  const { t } = useTranslation();
  const label = (id: string) => {
    const source = plan.candidates.find((item) => item.id === id);
    return source ? `${source.name} (${id})` : id;
  };
  const switching = plan.currentSourceId && plan.sourceId && plan.currentSourceId !== plan.sourceId;
  return (
    <>
      {(plan.candidates.length > 1 || plan.status === "choose_source" || plan.status === "source_missing") && (
        <label className="block min-w-0 space-y-1.5">
          <span className="font-medium">{t("providerAccounts.grokReview.source")}</span>
          <select
            className="block h-10 w-full min-w-0 rounded-md border bg-background px-2 text-sm"
            disabled={disabled || !plan.candidates.length}
            value={plan.sourceId ?? ""}
            onChange={(event) => onSelect(event.target.value)}
          >
            <option value="" disabled>{t("providerAccounts.grokReview.choose")}</option>
            {plan.candidates.map((item) => {
              const unavailable = !item.isEnabled || !item.compatible;
              return (
                <option key={item.id} value={item.id} disabled={unavailable}>
                  {label(item.id)}{unavailable ? ` · ${t("providerAccounts.grokReview.unavailable")}` : ""}
                </option>
              );
            })}
          </select>
        </label>
      )}
      {plan.status !== "ready" && plan.status !== "choose_source" && (
        <p role="alert" className="text-destructive">{t(statusLabels[plan.status])}</p>
      )}
      {plan.sourceId && (
        <div className="space-y-1 rounded-md border p-3 [overflow-wrap:anywhere]">
          {plan.action && <p className="font-medium">{t(`providerAccounts.grokReview.${plan.action}`)}</p>}
          {plan.currentSourceId && <p>{t("providerAccounts.grokReview.current")}: {label(plan.currentSourceId)}</p>}
          {plan.sourceId !== plan.currentSourceId && <p>{t("providerAccounts.grokReview.proposed")}: {label(plan.sourceId)}</p>}
          {switching && <p className="font-medium text-destructive">{t("providerAccounts.grokReview.switch")}</p>}
        </div>
      )}
      {plan.status === "ready" && !plan.addedModels.length && !plan.retainedModels.length && (
        <p className="text-muted-foreground">{t("providerAccounts.grokReview.empty")}</p>
      )}
      {groups.map(([field, key]) => {
        if (!plan[field].length) return null;
        const heading = t(`providerAccounts.grokReview.${key}`);
        return (
          <section key={field} className="min-w-0 space-y-1">
            <h3 className="font-medium">{heading} ({plan[field].length})</h3>
            <ul aria-label={heading} className="space-y-1 break-all font-mono text-xs text-muted-foreground">
              {plan[field].map((model) => <li key={model}>{model}</li>)}
            </ul>
          </section>
        );
      })}
    </>
  );
}

export function GrokCatalogReviewDialog({ accountKey, busy, onClose }: ReviewProps) {
  const { t } = useTranslation();
  const [sourceId, setSourceId] = useState<string>();
  const preview = useGrokCatalogPreview(accountKey, sourceId);
  const apply = useGrokCatalogApply();
  const submitting = useRef(false);
  const loading = preview.isPending || preview.fetchStatus !== "idle";
  const plan = !loading && preview.isSuccess && !apply.isError ? preview.data : null;

  function confirm() {
    if (submitting.current || busy || plan?.status !== "ready" || !canReviewGrokCatalog(useAuthStore.getState())) return;
    submitting.current = true;
    apply.mutate({ accountKey, sourceId: plan.sourceId, revision: plan.revision }, {
      onSuccess: onClose,
      onSettled: () => { submitting.current = false; },
    });
  }

  function refresh() {
    if (busy || loading || submitting.current) return;
    if (preview.data?.status === "source_missing" && sourceId) {
      setSourceId(undefined);
    } else {
      void preview.refetch();
    }
    apply.reset();
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !submitting.current) onClose(); }}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-clip p-0"
        showCloseButton={!apply.isPending}
      >
        <DialogHeader className="shrink-0 px-4 pt-5 pr-12 pb-3 text-left sm:px-6 sm:pr-12">
          <DialogTitle>{t("providerAccounts.grokReview.title")}</DialogTitle>
          <DialogDescription className="truncate" title={accountKey}>{accountKey}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 min-w-0 space-y-3 overflow-y-auto overscroll-contain px-4 pb-4 text-sm sm:px-6" aria-live="polite">
          <p className="text-muted-foreground">{t("providerAccounts.grokReview.scope")}</p>
          {loading ? (
            <p role="status">{t("providerAccounts.grokReview.check")}</p>
          ) : plan ? (
            <SourceComparison plan={plan} disabled={busy || apply.isPending} onSelect={setSourceId} />
          ) : (
            <p role="alert" className="text-destructive">
              {t(apply.isError ? applyErrorLabel(apply.error) : "providerAccounts.grokReview.failed")}
            </p>
          )}
        </div>
        <DialogFooter className="shrink-0 border-t px-4 py-3 sm:px-6">
          <Button type="button" variant="outline" disabled={apply.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          {plan?.status === "ready" ? (
            <Button type="button" className="h-auto min-h-9 min-w-0 whitespace-normal" disabled={busy || apply.isPending} onClick={confirm}>
              {t(apply.isPending ? "providerAccounts.grokReview.applying" : "providerAccounts.grokReview.apply")}
            </Button>
          ) : !loading && (
            <Button type="button" className="h-auto min-h-9 min-w-0 whitespace-normal" disabled={busy || apply.isPending} onClick={refresh}>
              {t("providerAccounts.grokReview.refresh")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
