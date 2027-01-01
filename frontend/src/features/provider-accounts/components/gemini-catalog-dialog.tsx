import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { listApiKeys } from "@/features/api-keys/api";
import type { ApiKey } from "@/features/api-keys/schemas";
import { grantedScope, useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  confirmGeminiCatalog, previewGeminiCatalog, revokeGeminiCatalog,
} from "@/features/provider-accounts/gemini-browser-api";
import type { ProviderAccount } from "@/features/provider-accounts/schemas";
import { ApiError } from "@/lib/api-client";

type Setup = NonNullable<ProviderAccount["geminiSetup"]>;
type Target = { accountKey: string; setup: Setup; operatorId: string };
type Action = "preview" | "confirm" | "revoke";
type Phase = "choose" | "review" | "granted" | "revokeReview" | "revoked" | "unknown" | "expired" | "unavailable" | "session";
const pickStyle = "mt-1 h-10 w-full min-w-0 rounded-md border bg-background px-2 text-sm";
const buttonStyle = "h-auto min-h-9 whitespace-normal";
const clientLabel = (key: ApiKey) => `${key.name} · …${key.id.slice(-8)}`;
const usable = (key: ApiKey) => key.isActive && (!key.expiresAt || Date.parse(key.expiresAt) > Date.now());

export function GeminiCatalogControl({ account, setup }: { account: ProviderAccount; setup: Setup }) {
  const operatorId = useAuthStore((state) => grantedScope(state.permissions, "api_keys:read") === "all" &&
    grantedScope(state.permissions, "api_keys:assign") === "all" ? state.user?.id : null);
  if (!operatorId || location.protocol !== "https:") return null;
  const scope = JSON.stringify([operatorId, account.accountKey, account.lastRefresh, setup]);
  return <CatalogDialog key={scope} operatorId={operatorId} accountKey={account.accountKey} setup={setup} />;
}

function CatalogDialog(target: Target) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline" className={`max-w-full ${buttonStyle}`}>
          {t("providerAccounts.geminiAccess.open")}
        </Button>
      </DialogTrigger>
      {open && <CatalogContent {...target} />}
    </Dialog>
  );
}

function CatalogContent({ operatorId, ...target }: Target) {
  const { t } = useTranslation();
  const [clientId, setClientId] = useState("");
  const [busy, setBusy] = useState<Action | null>(null);
  // An older inventory refresh must not unmount a submitted operation or erase its outcome.
  const [submitted, setSubmitted] = useState<ApiKey | null>(null);
  const writing = busy === "confirm" || busy === "revoke";
  const keys = useQuery({
    queryKey: ["api-keys", "list", "gemini-pilot", operatorId],
    queryFn: listApiKeys,
    gcTime: 0,
    retry: false,
    refetchOnMount: "always",
    enabled: !submitted,
    refetchInterval: 30_000,
  });
  const clients = submitted ? [submitted] : keys.data?.filter((item) => z.uuid().safeParse(item.id).success) ?? [];
  const client = clients.find((item) => item.id === clientId);
  const scope = client && JSON.stringify([client.id, client.name, client.keyPrefix, client.isActive, client.expiresAt]);
  return (
    <DialogContent className="max-h-[calc(100dvh-2rem)] grid-cols-[minmax(0,1fr)] overflow-y-auto p-4 text-sm [overflow-wrap:anywhere] sm:p-6"
      showCloseButton={!writing} onEscapeKeyDown={(event) => { if (writing) event.preventDefault(); }}
      onPointerDownOutside={(event) => { if (writing) event.preventDefault(); }}>
      <DialogHeader className="text-left">
        <DialogTitle className="pr-8">{t("providerAccounts.geminiAccess.title")}</DialogTitle>
        <DialogDescription>{t("providerAccounts.geminiAccess.description")}</DialogDescription>
      </DialogHeader>
      {!submitted && keys.isError ? (
        <>
          <p role="alert">{t("apiKeys.toasts.loadFailed")}</p>
          <Button variant="outline" disabled={keys.isFetching} onClick={() => void keys.refetch()}>{t("common.actions.retry")}</Button>
        </>
      ) : !submitted && (!keys.isFetchedAfterMount || !keys.isSuccess) ? (
        <p role="status">{t("common.loading")}</p>
      ) : !clients.length ? (
        <p role="status">{t("apiKeys.table.empty")}</p>
      ) : (
        <CatalogForm key={scope ?? ""} {...target} clients={clients} client={client} onSelect={setClientId}
          busy={busy} setBusy={setBusy} setSubmitted={setSubmitted} />
      )}
    </DialogContent>
  );
}

function CatalogForm({ accountKey, setup, clients, client, onSelect, busy, setBusy, setSubmitted }: Omit<Target, "operatorId"> & {
  clients: ApiKey[]; client?: ApiKey; onSelect: (id: string) => void;
  busy: Action | null; setBusy: (action: Action | null) => void; setSubmitted: (key: ApiKey | null) => void;
}) {
  const { t } = useTranslation();
  const [model, setModel] = useState("");
  const [phase, setPhase] = useState<Phase>("choose");
  const [beforeRevoke, setBeforeRevoke] = useState<Phase>("choose");
  const pending = useRef<AbortController | null>(null);
  const review = useRef<{ ref: string; until: number } | null>(null);
  useEffect(() => () => {
    pending.current?.abort();
    review.current = null;
    setBusy(null);
  }, [setBusy]);
  useEffect(() => {
    if (phase !== "review" || !review.current) return;
    const timer = window.setTimeout(() => {
      review.current = null;
      setPhase("expired");
    }, Math.max(0, review.current.until - Date.now()));
    return () => window.clearTimeout(timer);
  }, [phase]);

  async function submit(action: Action) {
    if (!client || pending.current || busy) return;
    const started = Date.now();
    const choice = review.current;
    review.current = null;
    if (action !== "revoke" && (!usable(client) || !setup.models.includes(model))) return setPhase("unavailable");
    if (action === "confirm" && (!choice || choice.until <= started)) return setPhase("expired");
    const request = new AbortController();
    pending.current = request;
    if (action !== "preview") setSubmitted(client);
    setBusy(action);
    setPhase("choose");
    try {
      if (action === "preview") {
        const expected = { label: setup.label, billing: setup.billing, model };
        const result = await previewGeminiCatalog(client.id, accountKey, expected, request.signal);
        if (request.signal.aborted) return;
        const until = Math.min(started + result.expiresInSeconds * 1000, client.expiresAt ? Date.parse(client.expiresAt) : Infinity);
        if (until <= Date.now()) return setPhase("expired");
        review.current = { ref: result.ref, until };
        setPhase("review");
      } else if (action === "confirm" && choice) {
        await confirmGeminiCatalog(choice.ref, model, request.signal);
        if (!request.signal.aborted) setPhase("granted");
      } else if (action === "revoke") {
        await revokeGeminiCatalog(client.id, request.signal);
        if (!request.signal.aborted) setPhase("revoked");
      }
    } catch (error) {
      if (request.signal.aborted) return;
      if (error instanceof ApiError && [401, 403].includes(error.status)) setPhase("session");
      else if (action === "preview" || (error instanceof ApiError && error.status === 409 &&
        error.code === "gemini_catalog_access_unavailable")) {
        setSubmitted(null);
        setPhase("unavailable");
      } else setPhase("unknown");
    } finally {
      if (pending.current === request && !request.signal.aborted) {
        pending.current = null;
        setBusy(null);
      }
    }
  }

  const selecting = !busy && ["choose", "expired", "unavailable"].includes(phase);
  const withdrawing = phase === "revokeReview" || phase === "revoked" || busy === "revoke";
  return (
    <>
      {!withdrawing && (
        <div className="rounded-md bg-muted p-3">
          <p className="font-medium">{t("providerAccounts.gemini.project")}: {setup.label}</p>
          <p>{t(setup.billing === "paid_api" ? "providerAccounts.gemini.paid" : "providerAccounts.gemini.free")}</p>
        </div>
      )}
      {selecting ? (
        <>
          <label>{t("apiKeys.createdDialog.keyLabel")}
            <select className={pickStyle} value={client?.id ?? ""} onChange={(e) => onSelect(e.target.value)}>
              <option value="">{t("apiKeys.editDialog.selectKey")}</option>
              {clients.map((item) => <option key={item.id} value={item.id}>{clientLabel(item)}</option>)}
            </select>
          </label>
          {client && !usable(client) && <p role="status">{t("providerAccounts.geminiAccess.inactive")}</p>}
          <label>{t("providerAccounts.gemini.model")}
            <select className={pickStyle} value={model} onChange={(e) => { setModel(e.target.value); setPhase("choose"); }}>
              <option value="">{t("providerAccounts.gemini.chooseModel")}</option>
              {setup.models.map((name) => <option key={name}>{name}</option>)}
            </select>
          </label>
        </>
      ) : client && (
        <div className="space-y-1">
          <p>{t("apiKeys.createdDialog.keyLabel")}: <bdi className="font-medium">{clientLabel(client)}</bdi></p>
          {!withdrawing && model && <p>{t("providerAccounts.gemini.model")}: <code>{model}</code></p>}
        </div>
      )}
      {busy && <p role="status">{t("providerAccounts.geminiAccess.busy")}</p>}
      {phase === "session" && <p role="alert">{t("providerAccounts.gemini.session")}</p>}
      {(phase === "expired" || phase === "unavailable" || phase === "unknown") && (
        <p role="alert" className="text-destructive">{t(`providerAccounts.geminiAccess.${phase}`)}</p>
      )}
      {(phase === "review" || phase === "revokeReview" || phase === "granted" || phase === "revoked") && (
        <p role="status" className="font-medium">{t(`providerAccounts.geminiAccess.${phase}`)}</p>
      )}
      {(phase === "granted" || phase === "unknown" || phase === "revoked") && (
        <p className="text-muted-foreground">{t("providerAccounts.geminiAccess.verify")}<br /><code>/api/gemini-pilot/v1/models</code></p>
      )}
      {!busy && (
        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:justify-end">
          {client && (selecting || phase === "granted" || phase === "unknown") && (
            <Button className={buttonStyle} variant="outline" onClick={() => { setBeforeRevoke(phase); setPhase("revokeReview"); }}>
              {t("providerAccounts.geminiAccess.revoke")}
            </Button>
          )}
          {selecting && <Button className={buttonStyle} disabled={!client || !usable(client) || !model} onClick={() => void submit("preview")}>
            {t("providerAccounts.geminiAccess.preview")}
          </Button>}
          {phase === "review" && <>
            <Button className={buttonStyle} variant="outline" onClick={() => { review.current = null; setPhase("choose"); }}>
              {t("providerAccounts.geminiAccess.change")}
            </Button>
            <Button className={buttonStyle} onClick={() => void submit("confirm")}>{t("providerAccounts.geminiAccess.confirm")}</Button>
          </>}
          {phase === "revokeReview" && <>
            <Button className={buttonStyle} variant="outline" onClick={() => setPhase(beforeRevoke)}>{t("common.cancel")}</Button>
            <Button className={buttonStyle} variant="destructive" onClick={() => void submit("revoke")}>
              {t("providerAccounts.geminiAccess.revokeConfirm")}
            </Button>
          </>}
          {!selecting && phase !== "review" && phase !== "revokeReview" && (
            <DialogClose asChild><Button className={buttonStyle}>{t("common.actions.close")}</Button></DialogClose>
          )}
        </div>
      )}
    </>
  );
}
