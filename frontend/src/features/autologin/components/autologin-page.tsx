import { useEffect, useId, useMemo, useState, type FormEvent, type MouseEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Play, RefreshCw, Square, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { AlertMessage } from "@/components/alert-message";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SpinnerBlock } from "@/components/ui/spinner";
import { Switch } from "@/components/ui/switch";
import {
  addAutologinSmsLinks,
  backAutologin,
  cancelAutologin,
  deleteAutologinAccount,
  clearAutologinPhone,
  clickAutologin,
  controlAutologinSms,
  getAutologinScreen,
  importAutologinBatch,
  listAutologinAccounts,
  reloadAutologin,
  retryAutologin,
  submitAutologinPhone,
  submitAutologinSms,
  type AutologinImportProvider,
} from "@/features/autologin/api";
import type { AutologinImportResponse } from "@/features/autologin/schemas";
import { SmsSettingsPanel } from "@/features/autologin/components/sms-settings";
import { decodeSeparator } from "@/features/autologin/utils";
import { cn } from "@/lib/utils";
import { getErrorMessage } from "@/utils/errors";

const SELECTED_KEY = "codex-lb-autologin-account";
const SEPARATORS_KEY = "codex-lb-autologin-separators";
const PROVIDER_LABELS: Record<AutologinImportProvider, string> = {
  openai: "autologin.import.providerOpenai",
  grok: "autologin.import.providerGrok",
  github_copilot: "autologin.import.providerCopilot",
  cursor: "autologin.import.providerCursor",
  gemini: "autologin.import.providerGemini",
  antigravity: "autologin.import.providerAntigravity",
};

type ActionInput = {
  kind: "retry" | "cancel" | "reload" | "back" | "phone" | "replace" | "clearPhone" | "sms" | "refreshSms" | "nextLink" | "retrySms" | "click" | "delete";
  n: number;
  value?: string;
  x?: number;
  y?: number;
};

function loadSeparators() {
  try {
    return JSON.parse(localStorage.getItem(SEPARATORS_KEY) ?? "{}") as {
      record?: string;
      emailPassword?: string;
      passwordTotp?: string;
    };
  } catch {
    return {};
  }
}

export function AutologinPage({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [savedSeparators] = useState(() => loadSeparators());
  const [selectedN, setSelectedN] = useState<number | null>(() => {
    const stored = Number(localStorage.getItem(SELECTED_KEY));
    return Number.isInteger(stored) && stored > 0 ? stored : null;
  });
  const [provider, setProvider] = useState<AutologinImportProvider>("openai");
  const copilotFormatId = useId();
  const isCopilot = provider === "github_copilot";
  const [text, setText] = useState("");
  const [smsLinks, setSmsLinks] = useState("");
  const [recordSeparator, setRecordSeparator] = useState(savedSeparators.record ?? "");
  const [emailPasswordSeparator, setEmailPasswordSeparator] = useState(savedSeparators.emailPassword ?? "");
  const [passwordTotpSeparator, setPasswordTotpSeparator] = useState(savedSeparators.passwordTotp ?? "");
  const [keepProfiles, setKeepProfiles] = useState(false);
  const [importResult, setImportResult] = useState<AutologinImportResponse | null>(null);
  const [phone, setPhone] = useState("");
  const [sms, setSms] = useState("");

  const accountsQuery = useQuery({
    queryKey: ["autologin", "accounts"],
    queryFn: listAutologinAccounts,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
  });
  const accounts = useMemo(() => accountsQuery.data?.accounts ?? [], [accountsQuery.data]);
  const selected = selectedN === null
    ? accounts.find((account) => account.auto.state !== "idle") ?? accounts[0] ?? null
    : accounts.find((account) => account.n === selectedN) ?? null;

  useEffect(() => {
    if (selectedN !== null) {
      localStorage.setItem(SELECTED_KEY, String(selectedN));
    }
  }, [selectedN]);

  useEffect(() => {
    localStorage.setItem(SEPARATORS_KEY, JSON.stringify({
      record: recordSeparator,
      emailPassword: emailPasswordSeparator,
      passwordTotp: passwordTotpSeparator,
    }));
  }, [recordSeparator, emailPasswordSeparator, passwordTotpSeparator]);

  const screenQuery = useQuery({
    queryKey: ["autologin", "screen", selected?.n],
    queryFn: () => getAutologinScreen((selected as NonNullable<typeof selected>).n),
    enabled: selected?.auto.window === true,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
    retry: false,
  });

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["autologin"] });
  };

  const importMutation = useMutation({
    mutationFn: importAutologinBatch,
    onSuccess: async (result) => {
      setText("");
      setSmsLinks("");
      setImportResult(result);
      const first = result.items[0];
      if (first) {
        setSelectedN(first.n);
      }
      toast.success(t("autologin.import.success", { count: result.queuedLogin }));
      await refresh();
    },
    onError: (error) => toast.error(getErrorMessage(error, t("autologin.import.failed"))),
  });

  const linksMutation = useMutation({
    mutationFn: addAutologinSmsLinks,
    onSuccess: async (result) => {
      setSmsLinks("");
      toast.success(t("autologin.import.smsLinksSuccess", { count: result.added }));
      await refresh();
    },
    onError: (error) => toast.error(getErrorMessage(error, t("autologin.import.smsLinksFailed"))),
  });

  const actionMutation = useMutation({
    mutationFn: async (input: ActionInput) => {
      switch (input.kind) {
        case "retry": return retryAutologin(input.n);
        case "delete": return deleteAutologinAccount(input.n);
        case "cancel": return cancelAutologin(input.n);
        case "reload": return reloadAutologin(input.n);
        case "back": return backAutologin(input.n);
        case "phone": return submitAutologinPhone(input.n, input.value ?? "");
        case "replace": return submitAutologinPhone(input.n, input.value ?? "", true);
        case "clearPhone": return clearAutologinPhone(input.n);
        case "sms": return submitAutologinSms(input.n, input.value ?? "");
        case "refreshSms": return controlAutologinSms(input.n, "refresh");
        case "nextLink": return controlAutologinSms(input.n, "next_link");
        case "retrySms": return controlAutologinSms(input.n, "retry");
        case "click": return clickAutologin(input.n, input.x ?? 0, input.y ?? 0);
      }
    },
    onSuccess: async (_result, input) => {
      if (input.kind === "delete") {
        setSelectedN(null);
      }
      if (input.kind === "phone" || input.kind === "replace") {
        setPhone("");
      }
      if (input.kind === "sms") {
        setSms("");
      }
      toast.success(t("autologin.action.sent"));
      await refresh();
    },
    onError: (error) => toast.error(getErrorMessage(error, t("autologin.action.failed"))),
  });

  const clickScreen = (event: MouseEvent<HTMLButtonElement>) => {
    if (!selected || !screenQuery.data) {
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) {
      return;
    }
    actionMutation.mutate({
      kind: "click",
      n: selected.n,
      x: Math.round((event.clientX - rect.left) * screenQuery.data.screenW / rect.width),
      y: Math.round((event.clientY - rect.top) * screenQuery.data.screenH / rect.height),
    });
  };

  const submitImport = (event: FormEvent) => {
    event.preventDefault();
    setImportResult(null);
    importMutation.mutate({
      provider,
      text,
      recordSeparator: recordSeparator ? decodeSeparator(recordSeparator) : undefined,
      emailPasswordSeparator: emailPasswordSeparator ? decodeSeparator(emailPasswordSeparator) : undefined,
      passwordTotpSeparator: passwordTotpSeparator ? decodeSeparator(passwordTotpSeparator) : undefined,
      keepProfiles,
      smsLinks: provider === "openai" ? smsLinks.trim() || undefined : undefined,
    });
  };

  const runAction = (kind: ActionInput["kind"], value?: string) => {
    if (selected) {
      actionMutation.mutate({ kind, n: selected.n, value });
    }
  };

  const queued = accounts.filter((account) => account.queue).sort((a, b) => (a.queue?.pos ?? 0) - (b.queue?.pos ?? 0));
  const attention = accounts.filter((account) => ["need_phone", "need_sms_code", "need_help", "waiting_owner", "failed", "parked"].includes(account.auto.state)).length;
  const busy = actionMutation.isPending;

  return (
    <div className="space-y-6">
      {embedded ? null : (
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{t("autologin.title")}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{t("autologin.description")}</p>
        </div>
      )}

      {accountsQuery.isError ? <AlertMessage variant="error">{getErrorMessage(accountsQuery.error)}</AlertMessage> : null}

      <div className="flex flex-wrap gap-2 text-xs">
        <Badge variant="secondary">{t("autologin.summary.total", { count: accounts.length })}</Badge>
        <Badge variant="secondary">{t("autologin.summary.queue", { count: queued.length })}</Badge>
        <Badge variant={attention ? "destructive" : "secondary"}>{t("autologin.summary.attention", { count: attention })}</Badge>
      </div>

      <div className="grid gap-5 xl:grid-cols-2">
        <section className="rounded-xl border border-border/60 bg-card p-4 sm:p-5">
          <h2 className="text-sm font-semibold">{t("autologin.import.title")}</h2>
          <p className="mt-1 text-xs text-muted-foreground">{t("autologin.import.description")}</p>
          <form className="mt-4 space-y-4" onSubmit={submitImport}>
            <label className="block space-y-1 text-xs">
              <span>{t("autologin.import.provider")}</span>
              <select
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={provider}
                disabled={importMutation.isPending}
                onChange={(event) => setProvider(event.target.value as AutologinImportProvider)}
              >
                <option value="openai">{t("autologin.import.providerOpenai")}</option>
                <option value="antigravity">{t("autologin.import.providerAntigravity")}</option>
                <option value="gemini">{t("autologin.import.providerGemini")}</option>
                <option value="cursor">{t("autologin.import.providerCursor")}</option>
                <option value="grok">{t("autologin.import.providerGrok")}</option>
                <option value="github_copilot">{t("autologin.import.providerCopilot")}</option>
              </select>
            </label>
            {isCopilot ? (
              <p id={copilotFormatId} className="text-xs text-muted-foreground">{t("autologin.import.copilotFormat")}</p>
            ) : null}
            <textarea
              className="min-h-36 w-full rounded-md border border-input bg-transparent px-3 py-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={isCopilot ? undefined : t(provider === "openai" ? "autologin.import.placeholder" : "autologin.import.placeholderOptionalTotp")}
              aria-label={t("autologin.import.batchLabel")}
              aria-describedby={isCopilot ? copilotFormatId : undefined}
              required
            />
            {provider === "openai" ? <label className="block space-y-1 text-xs">
              <span>{t("autologin.import.smsLinks")}</span>
              <textarea
                className="min-h-20 w-full rounded-md border border-input bg-transparent px-3 py-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                value={smsLinks}
                onChange={(event) => setSmsLinks(event.target.value)}
                placeholder={t("autologin.import.smsLinksPlaceholder")}
              />
              <Button
                type="button"
                className="mt-2"
                variant="outline"
                disabled={!smsLinks.trim() || linksMutation.isPending}
                onClick={() => linksMutation.mutate(smsLinks)}
              >
                {linksMutation.isPending ? t("autologin.import.running") : t("autologin.import.smsLinksSubmit")}
              </Button>
            </label> : null}
            <div className="grid gap-3 sm:grid-cols-3">
              <label className="space-y-1 text-xs">
                <span>{t("autologin.import.recordSeparator")}</span>
                <Input value={recordSeparator} onChange={(event) => setRecordSeparator(event.target.value)} placeholder="\\n" />
              </label>
              <label className="space-y-1 text-xs">
                <span>{t("autologin.import.emailPasswordSeparator")}</span>
                <Input value={emailPasswordSeparator} onChange={(event) => setEmailPasswordSeparator(event.target.value)} placeholder=":" />
              </label>
              <label className="space-y-1 text-xs">
                <span>{t("autologin.import.passwordTotpSeparator")}</span>
                <Input value={passwordTotpSeparator} onChange={(event) => setPasswordTotpSeparator(event.target.value)} placeholder=":" />
              </label>
            </div>
            <p className="text-xs text-muted-foreground">{t("autologin.import.separatorHint")}</p>
            <label className="flex items-start gap-3 text-xs">
              <Switch checked={keepProfiles} onCheckedChange={setKeepProfiles} aria-label={t("autologin.import.keepProfiles")} />
              <span>
                <span className="block font-medium">{t("autologin.import.keepProfiles")}</span>
                <span className="mt-0.5 block text-muted-foreground">{t("autologin.import.keepProfilesHint")}</span>
              </span>
            </label>
            <Button type="submit" disabled={!text.trim() || importMutation.isPending}>
              {importMutation.isPending ? t("autologin.import.running") : t("autologin.import.submit")}
            </Button>
          </form>
          {importResult ? (
            <div className="mt-4 space-y-2 text-xs">
              <AlertMessage variant={importResult.errors.length || importResult.skipped.length ? "warning" : "success"}>
                {t("autologin.import.result", { created: importResult.created, queued: importResult.queuedLogin, linked: importResult.linkedActive })}
              </AlertMessage>
              {importResult.errors.map((item) => <p key={`error-${item.line}`} className="text-destructive">{t("autologin.import.lineError", { line: item.line, reason: item.reason })}</p>)}
              {importResult.skipped.map((item) => <p key={`skip-${item.line}`} className="text-muted-foreground">{t("autologin.import.lineSkipped", { line: item.line, reason: item.reason ?? "" })}</p>)}
            </div>
          ) : null}
        </section>

        <section className="rounded-xl border border-border/60 bg-card p-4 sm:p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold">{selected ? t("autologin.current.title", { n: selected.n }) : t("autologin.current.none")}</h2>
              <p className="mt-1 break-all text-xs text-muted-foreground">{selected?.email || selected?.label || t("autologin.current.noEmail")}</p>
            </div>
            {selected ? <div className="flex flex-wrap justify-end gap-2">
              <Badge variant="secondary">{t(PROVIDER_LABELS[selected.provider])}</Badge>
              <Badge variant="outline">{t(`autologin.states.${selected.auto.state === "idle" ? selected.state : selected.auto.state}`, { defaultValue: selected.state })}</Badge>
            </div> : null}
          </div>
          {selected?.error || selected?.auto.error ? <AlertMessage className="mt-3" variant="error">{selected.error || selected.auto.error}</AlertMessage> : null}
          {selected?.queue ? <p className="mt-3 text-xs">{t("autologin.current.queuePosition", selected.queue)}</p> : null}
          {selected?.userCode && selected.verificationUrl ? (
            <div className="mt-3 rounded-lg bg-muted p-3 text-sm">
              <p className="font-mono text-lg">{selected.userCode}</p>
              <a className="mt-1 inline-block break-all text-xs text-primary underline" href={selected.verificationUrl} target="_blank" rel="noreferrer">{selected.verificationUrl}</a>
            </div>
          ) : null}

          {screenQuery.data ? (
            <button type="button" className="mt-4 block w-full cursor-crosshair rounded-lg border border-border p-0" onClick={clickScreen} disabled={actionMutation.isPending} aria-label={t("autologin.current.click")}>
              <img className="w-full rounded-lg" src={`data:image/jpeg;base64,${screenQuery.data.jpegB64}`} alt={t("autologin.current.screenAlt", { n: selectedN })} />
            </button>
          ) : (
            <div className="mt-4 grid min-h-32 place-items-center rounded-lg border border-dashed border-border text-center text-xs text-muted-foreground">
              {screenQuery.isLoading ? <SpinnerBlock /> : t("autologin.current.noScreen")}
            </div>
          )}
          {screenQuery.isError && selected?.auto.window ? <AlertMessage className="mt-2" variant="warning">{getErrorMessage(screenQuery.error)}</AlertMessage> : null}

          {selected ? (
            <div className="mt-4 space-y-3">
              {selected.auto.state === "need_phone" || selected.auto.state === "need_sms_code" ? (
                <form className="flex flex-col gap-2 sm:flex-row" onSubmit={(event) => { event.preventDefault(); runAction(selected.auto.state === "need_phone" ? "phone" : "replace", phone); }}>
                  <Input type="tel" value={phone} onChange={(event) => setPhone(event.target.value)} placeholder="+26771234567" aria-label={t("autologin.phone.label")} required />
                  <Button type="submit" disabled={busy || !phone.trim()}>{t(selected.auto.state === "need_phone" ? "autologin.phone.submit" : "autologin.phone.replace")}</Button>
                  {selected.auto.state === "need_phone" ? <Button type="button" variant="outline" disabled={busy || !phone.trim()} onClick={() => runAction("replace", phone)}>{t("autologin.phone.replaceSms")}</Button> : null}
                </form>
              ) : null}
              {selected.auto.state === "need_sms_code" ? (
                <form className="flex flex-col gap-2 sm:flex-row" onSubmit={(event) => { event.preventDefault(); runAction("sms", sms); }}>
                  <Input inputMode="numeric" pattern="[0-9]{4,10}" value={sms} onChange={(event) => setSms(event.target.value)} placeholder={t("autologin.sms.placeholder")} aria-label={t("autologin.sms.label")} required />
                  <Button type="submit" disabled={busy || !sms.trim()}>{t("autologin.sms.submit")}</Button>
                </form>
              ) : null}
              <div className="flex flex-wrap gap-2">
                {!selected.auto.window ? <Button size="sm" onClick={() => runAction("retry")} disabled={busy}><Play className="h-3.5 w-3.5" />{t("autologin.action.retry")}</Button> : null}
                {selected.auto.window ? <Button size="sm" variant="destructive" onClick={() => runAction("cancel")} disabled={busy}><Square className="h-3.5 w-3.5" />{t("autologin.action.cancel")}</Button> : null}
                {selected.auto.window ? <Button size="sm" variant="outline" onClick={() => runAction("reload")} disabled={busy}><RefreshCw className="h-3.5 w-3.5" />{t("autologin.action.reload")}</Button> : null}
                {selected.auto.window ? <Button size="sm" variant="outline" onClick={() => runAction("back")} disabled={busy}><ArrowLeft className="h-3.5 w-3.5" />{t("autologin.action.back")}</Button> : null}
                <Button size="sm" variant="outline" onClick={() => runAction("refreshSms")} disabled={busy}>{t("autologin.action.refreshSms")}</Button>
                <Button size="sm" variant="outline" onClick={() => runAction("nextLink")} disabled={busy}>{t("autologin.action.nextLink")}</Button>
                <Button size="sm" variant="outline" onClick={() => runAction("retrySms")} disabled={busy}>{t("autologin.action.retrySms")}</Button>
                <Button
                  size="sm"
                  variant="destructive"
                  disabled={busy}
                  onClick={() => {
                    if (window.confirm(t("autologin.action.deleteConfirm", { n: selected.n }))) {
                      runAction("delete");
                    }
                  }}
                >
                  <Trash2 className="h-3.5 w-3.5" />{t("autologin.action.delete")}
                </Button>
              </div>
            </div>
          ) : null}
        </section>
      </div>

      <SmsSettingsPanel />

      <section className="overflow-hidden rounded-xl border border-border/60 bg-card">
        <div className="border-b border-border/60 px-4 py-3">
          <h2 className="text-sm font-semibold">{t("autologin.accounts.title")}</h2>
        </div>
        {accountsQuery.isLoading ? <SpinnerBlock /> : (
          <div className="divide-y divide-border/60">
            {accounts.map((account) => (
              <button
                type="button"
                key={account.n}
                onClick={() => setSelectedN(account.n)}
                className={cn("grid w-full grid-cols-[auto_minmax(0,1fr)] gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/50 sm:grid-cols-[4rem_minmax(0,1fr)_auto]", selectedN === account.n && "bg-muted/60")}
              >
                <span className="font-mono text-xs">acc{account.n}</span>
                <span className="min-w-0">
                  <span className="block truncate text-sm">{account.email || account.label || t("autologin.current.noEmail")}</span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">{t(`autologin.states.${account.auto.state === "idle" ? account.state : account.auto.state}`, { defaultValue: account.stateRu || account.state })}{account.queue ? ` · ${t("autologin.current.queuePosition", account.queue)}` : ""}</span>
                </span>
                <Badge className="col-span-2 w-fit sm:col-span-1" variant={account.auto.state === "failed" ? "destructive" : "outline"}>{t(`autologin.states.${account.auto.state}`, { defaultValue: account.auto.state })}</Badge>
              </button>
            ))}
            {accounts.length === 0 ? <p className="p-6 text-center text-sm text-muted-foreground">{t("autologin.accounts.empty")}</p> : null}
          </div>
        )}
      </section>
    </div>
  );
}
