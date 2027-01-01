import { useState } from "react";
import { useTranslation } from "react-i18next";

import { AlertMessage } from "@/components/alert-message";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogFooter } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import type { GeminiRenewal, GeminiProject, GeminiSourceSelection } from "@/features/provider-accounts/gemini-browser-api";
import { useGeminiBrowserLogin, type GeminiSourceState } from "@/features/provider-accounts/hooks/use-gemini-browser-login";

const selectStyle = "h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm disabled:opacity-50";
const buttonStyle = "h-auto min-h-9 whitespace-normal";

function Consent({ projects, begin, renewal }: {
  renewal: boolean;
  projects: GeminiProject[];
  begin: (choice: GeminiProject, model: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState("");
  const [model, setModel] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const choice = projects.find((item) => item.ref === selected);
  const canSubmit = choice && choice.models.includes(model) && confirmed;

  return (
    <form className="space-y-4" onSubmit={(event) => {
      event.preventDefault();
      if (canSubmit) void begin(choice, model);
    }}>
      <div className="space-y-2">
        <Label htmlFor="gemini-project">{t("providerAccounts.gemini.project")}</Label>
        <select id="gemini-project" className={selectStyle} value={selected} required onChange={(event) => {
          setSelected(event.currentTarget.value);
          setModel("");
          setConfirmed(false);
        }}>
          <option value="">{t("providerAccounts.gemini.chooseProject")}</option>
          {projects.map(({ ref, label }) => <option key={ref} value={ref}>{label}</option>)}
        </select>
      </div>
      <div className="space-y-2">
        <Label htmlFor="gemini-model">{t("providerAccounts.gemini.model")}</Label>
        <select id="gemini-model" className={selectStyle} disabled={!choice} value={model} required onChange={(event) => {
          setModel(event.currentTarget.value);
          setConfirmed(false);
        }}>
          <option value="">{t("providerAccounts.gemini.chooseModel")}</option>
          {choice?.models.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
      </div>
      <div role="status" className="space-y-1 rounded-lg border bg-muted/40 p-3 text-sm">
        {choice && <p className="font-semibold">{t(choice.billing === "paid_api" ? "providerAccounts.gemini.paid" : "providerAccounts.gemini.free")}</p>}
        <p className="text-muted-foreground">{t("providerAccounts.gemini.billing")}</p>
      </div>
      <div className="flex items-start gap-2">
        <Checkbox id="gemini-consent" className="mt-0.5" disabled={!model} checked={confirmed}
          onCheckedChange={(checked) => setConfirmed(checked === true)} />
        <Label htmlFor="gemini-consent" className="leading-5">{t(renewal ? "providerAccounts.gemini.reconnectConsent" : "providerAccounts.gemini.consent")}</Label>
      </div>
      <DialogFooter>
        <Button type="submit" className={buttonStyle} disabled={!canSubmit}>{t("providerAccounts.gemini.start")}</Button>
      </DialogFooter>
    </form>
  );
}

function SourceStep({ selection, source, onDone, onConfirm, onRefresh }: {
  selection: GeminiSourceSelection;
  source: GeminiSourceState;
  onDone: () => void;
  onConfirm: () => void;
  onRefresh: () => void;
}) {
  const { t } = useTranslation();
  const { phase } = source;
  const canRefresh = source.phase === "failed" && source.retry;
  const canSkip = phase === "review" || phase === "loading" || canRefresh;
  return (
    <>
      <div className="space-y-2 text-sm sm:space-y-3" role="status">
        <p className="font-medium">{t("providerAccounts.gemini.success")}</p>
        {phase === "loading" && <p>{t("providerAccounts.gemini.sourceLoading")}</p>}
        {(phase === "review" || phase === "saving" || phase === "prepared") && (
          <div className="space-y-2 rounded-lg border bg-muted/40 p-3">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
              <span className="font-medium [overflow-wrap:anywhere]">{selection.label}</span>
              <span className="text-xs text-muted-foreground">
                {t(selection.billing === "paid_api" ? "providerAccounts.gemini.paid" : "providerAccounts.gemini.free")}
              </span>
            </div>
            <p className="font-mono [overflow-wrap:anywhere]">{selection.model}</p>
          </div>
        )}
        {phase === "review" && <p>{t("providerAccounts.gemini.sourceInfo")}</p>}
        {phase === "saving" && <p>{t("providerAccounts.gemini.sourceSaving")}</p>}
        {phase === "prepared" && <AlertMessage variant="success">{t("providerAccounts.gemini.sourceSaved")}</AlertMessage>}
        <p className="text-muted-foreground">{t("providerAccounts.gemini.next")}</p>
      </div>
      {source.phase === "failed" && (
        <div role="alert"><AlertMessage variant="warning" className="text-sm leading-5">{t(source.message)}</AlertMessage></div>
      )}
      <DialogFooter className="sm:flex-wrap">
        <Button type="button" className={buttonStyle} onClick={onDone} disabled={phase === "saving"}
          variant={canSkip ? "outline" : "default"}>
          {t(canSkip ? "providerAccounts.gemini.sourceSkip" : "common.actions.done")}
        </Button>
        {phase === "review" && (
          <Button type="button" className={buttonStyle} onClick={onConfirm}>{t("providerAccounts.gemini.sourceConfirm")}</Button>
        )}
        {canRefresh && (
          <Button type="button" className={buttonStyle} onClick={onRefresh}>{t("providerAccounts.gemini.sourceRefresh")}</Button>
        )}
      </DialogFooter>
    </>
  );
}

export function GeminiOnboardForm({ onDone, renewal }: { onDone: () => void; renewal?: GeminiRenewal }) {
  const { t } = useTranslation();
  const { state, begin, reset, refreshSource, confirmSource } = useGeminiBrowserLogin(renewal);
  if (state.status === "loading") return <p role="status" className="text-sm">{t("providerAccounts.gemini.loading")}</p>;
  if (state.status === "ready" && state.projects.length) return <Consent projects={state.projects} begin={begin} renewal={!!renewal} />;
  if (state.status === "ready" || state.status === "failed") {
    return (
      <>
        <div role="alert">
          <AlertMessage variant="warning" className="text-sm leading-5">
            {t(state.status === "failed" ? state.message : "providerAccounts.gemini.noProjects")}
          </AlertMessage>
        </div>
        <Button className={buttonStyle} variant="outline" onClick={renewal ? onDone : reset}>{t(renewal ? "common.actions.close" : "providerAccounts.gemini.retry")}</Button>
      </>
    );
  }
  if (state.status === "reconnected") {
    return (
      <>
        <div role="status">
          <AlertMessage variant="success">{t("providerAccounts.gemini.reconnected")}</AlertMessage>
          <p className="mt-2 break-all">{renewal?.label} · {state.model}</p>
        </div>
        <Button onClick={onDone}>{t("common.actions.done")}</Button>
      </>
    );
  }
  if (state.status === "success") {
    return <SourceStep selection={state.selection} source={state.source} onDone={onDone}
      onRefresh={refreshSource} onConfirm={() => void confirmSource()} />;
  }
  return (
    <>
      <div role="status" className="space-y-1 text-sm">
        {state.status === "pending" && <p className="font-medium break-all">{state.label} · {state.model}</p>}
        <p>{t(state.status === "starting" ? "providerAccounts.gemini.preparing" : "providerAccounts.gemini.waiting")}</p>
      </div>
      {state.status === "pending" && (
        <Button className={buttonStyle} asChild>
          <a href={state.link} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{t("providerAccounts.gemini.open")}</a>
        </Button>
      )}
      <Button className={buttonStyle} variant="outline" onClick={renewal ? onDone : reset}>{t("providerAccounts.gemini.cancel")}</Button>
    </>
  );
}
