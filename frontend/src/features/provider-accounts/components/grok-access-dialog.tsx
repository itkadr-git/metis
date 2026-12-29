import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ApiKeyEditDialog } from "@/features/api-keys/components/api-key-edit-dialog";
import type { ApiKey, ApiKeyUpdateRequest } from "@/features/api-keys/schemas";
import { useApiKeys } from "@/features/apis/hooks/use-apis";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  canManageGrokAccess,
  currentGrokSource,
  grokKeyAccess,
  sameGrokSource,
  type ConfiguredGrokSource,
} from "@/features/provider-accounts/grok-access";
import { useProviderAccounts } from "@/features/provider-accounts/hooks/use-provider-accounts";
import type { ProviderAccount } from "@/features/provider-accounts/schemas";

import { GrokProbePanel } from "./grok-probe-panel";
import { GrokSourceSetupControls } from "./grok-source-setup-controls";

type GrokAccessDialogProps = {
  accountKey: string;
  canManage: boolean;
  canSync: boolean;
  onClose: () => void;
};

type Review = { key: ApiKey; source: ConfiguredGrokSource };

export function GrokAccessDialog({ accountKey, canManage, canSync, onClose }: GrokAccessDialogProps) {
  const { t } = useTranslation();
  const [selectedId, setSelectedId] = useState("");
  const [review, setReview] = useState<Review | null>(null);
  const [changed, setChanged] = useState(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const accounts = useProviderAccounts("grok", true, { refreshOnMount: true });
  const matches = (item: ProviderAccount) => item.provider === "grok" && item.accountKey === accountKey;
  const account = accounts.isFetchedAfterMount && accounts.isSuccess ? accounts.data.accounts.find(matches) : undefined;
  const source = currentGrokSource(account);
  const { apiKeysQuery: keys, updateMutation } = useApiKeys({
    enabled: canManage && !!source,
    refreshOnMount: true,
    updateNotice: (updated) => source && updated.sourceAssignmentScopeEnabled && updated.assignedSourceIds.includes(source.sourceId)
      ? t("providerAccounts.grokAccess.saved") : t("apiKeys.toasts.updated"),
  });
  const choices = canManage && source && keys.isFetchedAfterMount && keys.isSuccess ? keys.data : [];
  const selected = choices.find((key) => key.id === selectedId);
  const access = selected && source ? grokKeyAccess(selected, source) : null;

  if (review && canManage) {
    const submit = async (payload: ApiKeyUpdateRequest) => {
      const refreshed = await accounts.refetch();
      if (!mounted.current || !canManageGrokAccess(useAuthStore.getState())) return;
      const current = refreshed.isSuccess ? currentGrokSource(refreshed.data.accounts.find(matches)) : null;
      if (!sameGrokSource(review.source, current)) {
        setReview(null);
        setSelectedId("");
        setChanged(true);
        throw new Error("grok_source_changed");
      }
      await updateMutation.mutateAsync({ keyId: review.key.id, payload });
    };
    return (
      <ApiKeyEditDialog
        open
        apiKey={review.key}
        suggestedSourceId={review.source.sourceId}
        busy={updateMutation.isPending}
        onOpenChange={(open) => { if (!open) onClose(); }}
        onSubmit={submit}
      />
    );
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-cols-[minmax(0,1fr)] overflow-y-auto p-4 text-sm sm:p-6">
        <DialogHeader className="pr-8 text-left">
          <DialogTitle>{t("providerAccounts.grokAccess.title")}</DialogTitle>
          <DialogDescription className="break-all">{account?.displayName || account?.email || accountKey}</DialogDescription>
        </DialogHeader>
        {changed && <p role="alert" className="text-destructive">{t("providerAccounts.grokAccess.changed")}</p>}
        {!accounts.isFetchedAfterMount && accounts.isFetching ? (
          <p role="status">{t("common.loading")}</p>
        ) : !source ? (
          <div className="space-y-2">
            {account?.sourceSetup && account.state === "active" && account.sourceSetup.status !== "configured" ? (
              <GrokSourceSetupControls accountKey={accountKey} setup={account.sourceSetup} canSync={canSync} stateBusy={accounts.isFetching} />
            ) : (
              <p role="status">{t(account && account.state !== "active"
                ? "providerAccounts.grokSetup.status.account_inactive" : "providerAccounts.grokAccess.unavailable")}</p>
            )}
            <Button type="button" variant="outline" disabled={accounts.isFetching} onClick={() => void accounts.refetch()}>
              {t("providerAccounts.grokAccess.refresh")}
            </Button>
          </div>
        ) : (
          <>
            <p>{t("providerAccounts.grokAccess.description")}</p>
            {canManage && (
              <div className="space-y-2">
                {keys.error ? (
                  <>
                    <p role="alert">{t("providerAccounts.grokAccess.loadFailed")}</p>
                    <Button type="button" variant="outline" onClick={() => void keys.refetch()} disabled={keys.isFetching}>
                      {t("providerAccounts.grokAccess.refresh")}
                    </Button>
                  </>
                ) : !keys.isFetchedAfterMount || keys.isPending ? (
                  <p role="status">{t("common.loading")}</p>
                ) : choices.length === 0 ? (
                  <p>{t("providerAccounts.grokAccess.noKeys")}</p>
                ) : (
                  <label className="block space-y-1.5">
                    <span className="font-medium">{t("providerAccounts.grokAccess.keys")}</span>
                    <select
                      className="block h-10 w-full min-w-0 rounded-md border bg-background px-2 text-sm"
                      value={selected?.id ?? ""}
                      onChange={(event) => { setSelectedId(event.target.value); setChanged(false); }}
                    >
                      <option value="">{t("providerAccounts.grokAccess.choose")}</option>
                      {choices.map((key) => <option key={key.id} value={key.id}>{key.name}</option>)}
                    </select>
                  </label>
                )}
                <a className="inline-block text-sm underline underline-offset-4" href="/apis">{t("providerAccounts.grokAccess.manage")}</a>
              </div>
            )}
            <div className="space-y-2" aria-live="polite">
              {access?.reason && <p role="status">{t(`providerAccounts.grokAccess.${access.reason}`)}</p>}
              {(!access || access.models.length > 0) && (
                <>
                  <p id="grok-access-models" className="font-medium">
                    {t(access ? "providerAccounts.grokAccess.models" : "providerAccounts.grokSetup.models")}
                  </p>
                  <ul aria-labelledby="grok-access-models" className="max-h-40 space-y-1 overflow-y-auto rounded-md border p-2 font-mono text-xs break-all">
                    {(access?.models ?? source.models).map((model) => <li key={model}>{model}</li>)}
                  </ul>
                </>
              )}
            </div>
            {selected && access && !access.reason && (
              <Button
                type="button"
                className="h-auto min-h-9 w-full whitespace-normal"
                disabled={accounts.isFetching || keys.isFetching}
                onClick={() => setReview({ key: selected, source })}
              >
                {t("providerAccounts.grokAccess.review")}
              </Button>
            )}
            {selected && access?.reason === "assigned" && (
              <GrokProbePanel
                key={`${selected.id}:${access.models.join("|")}`}
                accountKey={accountKey}
                apiKeyId={selected.id}
                models={access.models}
                disabled={accounts.isFetching || keys.isFetching}
              />
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
