import { useEffect, useMemo, useState, type FormEvent, type MouseEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Play, RefreshCw, Square, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { AlertMessage } from "@/components/alert-message";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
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
  type AutologinProvider,
  reloadAutologin,
  retryAutologin,
  submitAutologinPhone,
  submitAutologinSms,
} from "@/features/autologin/api";
import type { AutologinAccount, AutologinImportResponse } from "@/features/autologin/schemas";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { CursorOnboardForm } from "@/features/provider-accounts/components/cursor-onboard-form";
import { CURSOR_PROVIDER_KEY } from "@/features/provider-accounts/schemas";
import { SmsSettingsPanel } from "@/features/autologin/components/sms-settings";
import { decodeSeparator } from "@/features/autologin/utils";
import { readPreference, savePreference } from "@/lib/appearance-storage";
import { cn } from "@/lib/utils";
import { getErrorMessage } from "@/utils/errors";

const SELECTED_KEY = "codex-lb-autologin-account";
const SEPARATORS_KEY = "codex-lb-autologin-separators";

type ActionInput = {
  kind: "retry" | "cancel" | "reload" | "back" | "phone" | "replace" | "clearPhone" | "sms" | "refreshSms" | "nextLink" | "retrySms" | "click" | "delete";
  n: number;
  value?: string;
  x?: number;
  y?: number;
};

function loadSeparators() {
  try {
    return JSON.parse(readPreference(SEPARATORS_KEY) ?? "{}") as {
      record?: string;
      emailPassword?: string;
      passwordTotp?: string;
    };
  } catch {
    return {};
  }
}

export type AutologinFilter = "running" | "queued" | "attention" | "errors" | "done" | "all";
const AUTOLOGIN_FILTERS: AutologinFilter[] = ["running", "queued", "attention", "errors", "done", "all"];
const RUNNING_AUTO_STATES = ["auto_login", "running"];
const ATTENTION_AUTO_STATES = ["need_phone", "need_sms_code", "need_help", "waiting_owner", "parked"];

type Translator = ReturnType<typeof useTranslation>["t"];

function accountCategory(account: AutologinAccount): Exclude<AutologinFilter, "all"> | "idle" {
  const autoState = account.auto.state;
  if (account.auto.window || RUNNING_AUTO_STATES.includes(autoState)) return "running";
  if (ATTENTION_AUTO_STATES.includes(autoState)) return "attention";
  if (autoState === "failed" || autoState === "rate_limited" || account.auto.halt || Boolean(account.error || account.auto.error)) return "errors";
  if (account.queue) return "queued";
  if (account.state === "done" || autoState === "done") return "done";
  return "idle";
}

function accountStopReason(account: AutologinAccount, t: Translator): string | null {
  const error = account.auto.error || account.error;
  if (error) return error;
  if (account.auto.halt) return t("autologin.reason.halt");
  if (account.auto.failures > 0) return t("autologin.reason.failures", { count: account.auto.failures });
  return null;
}

type RowAction = { key: string; kind: "select" | "retry" };

function accountRowAction(account: AutologinAccount): RowAction | null {
  const autoState = account.auto.state;
  if (accountCategory(account) === "running") return { key: "autologin.row.openScreen", kind: "select" };
  if (autoState === "need_phone") return { key: "autologin.row.enterPhone", kind: "select" };
  if (autoState === "need_sms_code") return { key: "autologin.row.enterCode", kind: "select" };
  if (autoState === "need_help" || autoState === "waiting_owner") return { key: "autologin.row.open", kind: "select" };
  if (autoState === "parked") return { key: "autologin.row.resume", kind: "retry" };
  if ((autoState === "failed" || account.auto.halt) && !account.auto.window) return { key: "autologin.row.retry", kind: "retry" };
  return null;
}

type AutologinPageProps = {
  embedded?: boolean;
  emailGroup?: boolean;
  onRecover?: (accountId: string, action: "reauth" | "remove") => void;
};

export function AutologinPage({ embedded = false, emailGroup = false, onRecover }: AutologinPageProps) {
  const { t } = useTranslation();
  const [showEmail, setShowEmail] = useState(emailGroup);
  const queryClient = useQueryClient();
  const [savedSeparators] = useState(() => loadSeparators());
  const [selectedN, setSelectedN] = useState<number | null>(() => {
    const stored = Number(readPreference(SELECTED_KEY));
    return Number.isInteger(stored) && stored > 0 ? stored : null;
  });
  const [text, setText] = useState("");
  const canConnectCursor = useAuthStore((state) => state.authenticated && state.role === "admin"
    && state.canWrite && state.can("accounts:write"));
  const [service, setService] = useState<AutologinProvider | typeof CURSOR_PROVIDER_KEY>("openai");
  const [cursorBusy, setCursorBusy] = useState(false);
  const provider = service === CURSOR_PROVIDER_KEY && !canConnectCursor ? "openai" : service;
  const isCursor = provider === CURSOR_PROVIDER_KEY;
  const [smsLinks, setSmsLinks] = useState("");
  const [recordSeparator, setRecordSeparator] = useState(savedSeparators.record ?? "");
  const [emailPasswordSeparator, setEmailPasswordSeparator] = useState(savedSeparators.emailPassword ?? "");
  const [passwordTotpSeparator, setPasswordTotpSeparator] = useState(savedSeparators.passwordTotp ?? "");
  const [keepProfiles, setKeepProfiles] = useState(false);
  const [importResult, setImportResult] = useState<AutologinImportResponse | null>(null);
  const [phone, setPhone] = useState("");
  const [sms, setSms] = useState("");
  const [filter, setFilter] = useState<AutologinFilter>("all");

  const accountsQuery = useQuery({
    queryKey: ["autologin", "accounts"],
    queryFn: listAutologinAccounts,
    enabled: !isCursor,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
  });
  const accounts = useMemo(() => accountsQuery.data?.accounts ?? [], [accountsQuery.data]);
  const selected = selectedN === null
    ? accounts.find((account) => account.auto.state !== "idle") ?? accounts[0] ?? null
    : accounts.find((account) => account.n === selectedN) ?? null;

  useEffect(() => {
    if (selectedN !== null) {
      savePreference(SELECTED_KEY, String(selectedN));
    }
  }, [selectedN]);

  useEffect(() => {
    savePreference(SEPARATORS_KEY, JSON.stringify({
      record: recordSeparator,
      emailPassword: emailPasswordSeparator,
      passwordTotp: passwordTotpSeparator,
    }));
  }, [recordSeparator, emailPasswordSeparator, passwordTotpSeparator]);

  const screenQuery = useQuery({
    queryKey: ["autologin", "screen", selected?.n],
    queryFn: () => getAutologinScreen((selected as NonNullable<typeof selected>).n),
    enabled: !isCursor && !showEmail && selected?.auto.window === true,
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
    if (provider === CURSOR_PROVIDER_KEY) return;
    setImportResult(null);
    importMutation.mutate({
      text,
      provider,
      recordSeparator: recordSeparator ? decodeSeparator(recordSeparator) : undefined,
      emailPasswordSeparator: emailPasswordSeparator ? decodeSeparator(emailPasswordSeparator) : undefined,
      passwordTotpSeparator: passwordTotpSeparator ? decodeSeparator(passwordTotpSeparator) : undefined,
      keepProfiles,
      smsLinks: smsLinks.trim() || undefined,
    });
  };

  const runAction = (kind: ActionInput["kind"], value?: string) => {
    if (selected) {
      actionMutation.mutate({ kind, n: selected.n, value });
    }
  };

  const queued = accounts.filter((account) => account.queue).sort((a, b) => (a.queue?.pos ?? 0) - (b.queue?.pos ?? 0));
  const categorized = useMemo(
    () => accounts.map((account) => ({ account, category: accountCategory(account) })),
    [accounts],
  );
  const counts = useMemo(() => {
    const result = { running: 0, queued: 0, attention: 0, errors: 0, done: 0, idle: 0 };
    for (const { category } of categorized) {
      result[category] += 1;
    }
    return result;
  }, [categorized]);
  const active = categorized.find(({ category }) => category === "running")?.account ?? null;
  const emailAccounts = accounts.filter((account) =>
    account.provider === "openai" && account.auto.step === "email_code" && account.emailRecoveryAccountId,
  );
  const healthCounts = {
    reauth: accountsQuery.data?.poolReauthCount ?? accounts.filter((account) => account.state === "reauth_required").length,
    emailHalt: accountsQuery.data?.poolReauthCount === undefined
      ? accounts.filter((account) => account.auto.halt && account.auto.step === "email_code").length
      : emailAccounts.filter((account) => account.auto.halt).length,
    halted: accounts.filter((account) => account.auto.halt).length,
  };
  const nextQueued = queued[0] ?? null;
  const visibleAccounts = filter === "all"
    ? accounts
    : accounts.filter((account) => accountCategory(account) === filter);
  const busy = actionMutation.isPending;
  const heading = embedded ? null : (
    <div>
      <h1 className="text-2xl font-semibold tracking-tight">{t("autologin.title")}</h1>
      <p className="mt-1 text-sm text-muted-foreground">{t("autologin.description")}</p>
    </div>
  );
  const serviceSelector = (
    <div className="space-y-1 text-xs">
      <span>{t("autologin.import.provider")}</span>
      <Select value={provider} disabled={importMutation.isPending || cursorBusy} onValueChange={(value) => {
        if (value !== "openai" && value !== "grok" && value !== CURSOR_PROVIDER_KEY) return;
        if (isCursor || value === CURSOR_PROVIDER_KEY) {
          setText("");
          setSmsLinks("");
          setPhone("");
          setSms("");
          setImportResult(null);
        }
        setService(value);
      }}>
        <SelectTrigger className="w-full" aria-label={t("autologin.import.provider")}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="openai">{t("autologin.import.providerOpenai")}</SelectItem>
          <SelectItem value="grok">{t("autologin.import.providerGrok")}</SelectItem>
          {canConnectCursor && <SelectItem value={CURSOR_PROVIDER_KEY}>{t("providerAccounts.providers.cursor")}</SelectItem>}
        </SelectContent>
      </Select>
    </div>
  );

  if (showEmail && onRecover) {
    return (
      <section aria-label={t("autologin.emailGroup.title")} className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold">{t("autologin.emailGroup.title")} · {emailAccounts.length}</h2>
          <Button size="sm" variant="outline" onClick={() => setShowEmail(false)}>
            <ArrowLeft className="size-4" />{t("autologin.emailGroup.back")}
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">{t("autologin.emailGroup.help")}</p>
        {accountsQuery.isError ? <AlertMessage variant="error">{getErrorMessage(accountsQuery.error)}</AlertMessage>
          : accountsQuery.isLoading ? <SpinnerBlock />
          : emailAccounts.length === 0 ? <p className="text-sm">{t("autologin.emailGroup.empty")}</p>
          : (
            <ul className="divide-y rounded-xl border bg-card">
              {emailAccounts.map((account) => {
                const target = account.emailRecoveryAccountId;
                if (!target) return null;
                const waiting = account.auto.window;
                return (
                  <li key={account.n} className="flex flex-wrap items-center justify-between gap-3 p-3 sm:p-4">
                    <div className="min-w-0 space-y-1">
                      <div className="font-mono text-xs text-muted-foreground">acc{account.n}</div>
                      <div className="break-all text-sm font-medium">{account.email || account.label}</div>
                      {waiting && <p className="text-xs text-muted-foreground">{t("autologin.emailGroup.waiting")}</p>}
                    </div>
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      {waiting ? (
                        <Button size="sm" variant="outline" disabled={busy || accountsQuery.isFetching}
                          onClick={() => actionMutation.mutate({ kind: "cancel", n: account.n })}>
                          {t("autologin.emailGroup.stop")}
                        </Button>
                      ) : (
                        <>
                          <Button size="sm" disabled={busy || accountsQuery.isFetching} onClick={() => onRecover(target, "reauth")}>
                            {t("autologin.emailGroup.verify")}
                          </Button>
                          <Button size="sm" variant="outline" className="text-destructive" disabled={busy || accountsQuery.isFetching} onClick={() => onRecover(target, "remove")}>
                            {t("autologin.emailGroup.remove")}
                          </Button>
                        </>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
      </section>
    );
  }

  if (isCursor) {
    return (
      <div className="mx-auto max-w-xl space-y-6">
        {heading}
        <section className="space-y-4 rounded-xl border border-border/60 bg-card p-4 sm:p-5">
          {serviceSelector}
          <h2 className="text-sm font-semibold">{t("providerAccounts.onboardDialog.cursor.browser.title")}</h2>
          <CursorOnboardForm onBusyChange={setCursorBusy} />
        </section>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {heading}

      {accountsQuery.isError ? <AlertMessage variant="error">{getErrorMessage(accountsQuery.error)}</AlertMessage> : null}

      <section className="rounded-xl border border-border/60 bg-card p-4 sm:p-5">
        <h2 className="text-sm font-semibold">{t("autologin.summary.title")}</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          {active
            ? t("autologin.summary.active", { n: active.n, name: active.email || active.label || t("autologin.current.noEmail") })
            : t("autologin.summary.idle")}
          {active?.queue ? ` · ${t("autologin.current.queuePosition", active.queue)}` : ""}
          {!active && nextQueued?.queue ? ` ${t("autologin.summary.nextInQueue", { n: nextQueued.n, pos: nextQueued.queue.pos, total: nextQueued.queue.total })}` : ""}
        </p>
        <div className="mt-3 flex flex-wrap gap-2 text-xs" role="group" aria-label={t("autologin.filter.label")}>
          {AUTOLOGIN_FILTERS.map((key) => {
            const count = key === "all" ? accounts.length : counts[key];
            const pressed = filter === key;
            return (
              <button
                key={key}
                type="button"
                aria-pressed={pressed}
                onClick={() => setFilter(key)}
                className={cn(
                  "rounded-full border px-3 py-1 font-medium transition-colors",
                  pressed
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-transparent text-muted-foreground hover:bg-muted/50",
                )}
              >
                {t(`autologin.filter.${key}`)} · {count}
              </button>
            );
          })}
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground">{t("autologin.summary.health", healthCounts)}</p>
          {onRecover && accountsQuery.data?.poolReauthCount !== undefined && (
            <Button size="sm" variant="outline" onClick={() => setShowEmail(true)}>
              {t("autologin.emailGroup.title")} · {emailAccounts.length}
            </Button>
          )}
        </div>
      </section>

      <div className="grid gap-5 xl:grid-cols-2">
        <section className="rounded-xl border border-border/60 bg-card p-4 sm:p-5">
          <h2 className="text-sm font-semibold">{t("autologin.import.title")}</h2>
          <p className="mt-1 text-xs text-muted-foreground">{t("autologin.import.description")}</p>
          <form className="mt-4 space-y-4" onSubmit={submitImport}>
            {serviceSelector}
            <textarea
              className="min-h-36 w-full rounded-md border border-input bg-transparent px-3 py-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={t(provider === "grok" ? "autologin.import.placeholderGrok" : "autologin.import.placeholder")}
              aria-label={t("autologin.import.batchLabel")}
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
            {selected ? <Badge variant="outline">{t(`autologin.states.${selected.auto.state === "idle" ? selected.state : selected.auto.state}`, { defaultValue: selected.state })}</Badge> : null}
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
            {visibleAccounts.map((account) => {
              const category = accountCategory(account);
              const reason = accountStopReason(account, t);
              const action = accountRowAction(account);
              const stateLabel = t(
                `autologin.states.${account.auto.state === "idle" ? account.state : account.auto.state}`,
                { defaultValue: account.stateRu || account.state },
              );
              return (
                <div
                  key={account.n}
                  className={cn("grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 sm:gap-3", selectedN === account.n && "bg-muted/60")}
                >
                  <button
                    type="button"
                    onClick={() => setSelectedN(account.n)}
                    className="grid w-full grid-cols-[auto_minmax(0,1fr)] gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/50"
                  >
                    <span className="font-mono text-xs">acc{account.n}</span>
                    <span className="min-w-0">
                      <span className="block truncate text-sm">{account.email || account.label || t("autologin.current.noEmail")}</span>
                      <span className="mt-0.5 block text-xs text-muted-foreground">
                        {stateLabel}
                        {account.queue ? ` · ${t("autologin.current.queuePosition", account.queue)}` : ""}
                      </span>
                      {reason ? <span className="mt-0.5 block truncate text-xs text-destructive">{reason}</span> : null}
                    </span>
                  </button>
                  <div className="flex flex-wrap items-center justify-end gap-2 py-3 pr-4">
                    {action ? (
                      <Button
                        size="sm"
                        variant={action.kind === "retry" ? "outline" : "secondary"}
                        disabled={busy}
                        onClick={() => {
                          if (action.kind === "select") {
                            setSelectedN(account.n);
                          } else {
                            actionMutation.mutate({ kind: "retry", n: account.n });
                          }
                        }}
                      >
                        {t(action.key)}
                      </Button>
                    ) : null}
                    <Badge
                      className="w-fit"
                      variant={category === "errors" ? "destructive" : category === "running" ? "default" : "outline"}
                    >
                      {stateLabel}
                    </Badge>
                  </div>
                </div>
              );
            })}
            {accounts.length === 0 ? <p className="p-6 text-center text-sm text-muted-foreground">{t("autologin.accounts.empty")}</p> : null}
            {accounts.length > 0 && visibleAccounts.length === 0 ? <p className="p-6 text-center text-sm text-muted-foreground">{t("autologin.accounts.emptyFiltered")}</p> : null}
          </div>
        )}
      </section>
    </div>
  );
}
