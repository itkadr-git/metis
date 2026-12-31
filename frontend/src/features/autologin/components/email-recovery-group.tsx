import { useState } from "react";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";

import { AlertMessage } from "@/components/alert-message";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SpinnerBlock } from "@/components/ui/spinner";
import { PoolRemovalDialog, type PoolRemovalTarget } from "@/features/accounts/components/pool-removal-dialog";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { listAutologinAccounts } from "@/features/autologin/api";
import { emailRecoveries, isRunning, type EmailRecovery } from "@/features/autologin/queue";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { cn } from "@/lib/utils";
import { getErrorMessage } from "@/utils/errors";

function removalTargets(rows: EmailRecovery[]): PoolRemovalTarget[] {
  return rows.filter((row) => row.poolStatus === "reauth_required" && !isRunning(row)).map((row) => ({
    accountId: row.emailRecoveryAccountId,
    label: `acc${row.n} · ${row.email || row.label}`,
    status: "reauth_required",
  }));
}

async function revalidate() {
  return removalTargets(emailRecoveries((await listAutologinAccounts()).accounts));
}

type Props = {
  rows: EmailRecovery[];
  loading: boolean;
  error: Error | null;
  busy: boolean;
  onBack: () => void;
  onCancel: (n: number) => void;
  onRecover: (accountId: string, action: "reauth" | "remove") => void;
};

export function EmailRecoveryGroup({ rows, loading, error, busy, onBack, onCancel, onRecover }: Props) {
  const { t } = useTranslation();
  const blurred = usePrivacyStore((state) => state.blurred);
  const canWrite = useAuthStore((state) => state.authenticated && state.role === "admin"
    && state.canWrite && state.can("accounts:write"));
  const [picked, setPicked] = useState<PoolRemovalTarget[]>([]);
  const [review, setReview] = useState<PoolRemovalTarget[] | null>(null);
  const eligible = canWrite && !error ? removalTargets(rows) : [];
  const byId = new Map(eligible.map((target) => [target.accountId, target]));
  const selected = picked.filter((target) => byId.get(target.accountId)?.label === target.label);
  if (selected.length !== picked.length) setPicked(selected);
  const checked = new Set(selected.map((target) => target.accountId));
  return (
    <section aria-label={t("autologin.emailGroup.title")} className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{t("autologin.emailGroup.title")} · {rows.length}</h2>
        <Button size="sm" variant="outline" onClick={onBack}>
          <ArrowLeft className="size-4" />{t("autologin.emailGroup.back")}
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">{t("autologin.emailGroup.help")}</p>
      {eligible.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy || selected.length === eligible.length}
            onClick={() => setPicked(eligible)}>{t("autologin.emailGroup.selectAvailable", { count: eligible.length })}</Button>
          {selected.length > 0 && <>
            <Button size="sm" variant="ghost" onClick={() => setPicked([])}>{t("autologin.emailGroup.clear")}</Button>
            <Button size="sm" variant="destructive" className="h-auto min-h-8 max-w-full whitespace-normal"
              disabled={busy} onClick={() => setReview(selected)}>
              {t("autologin.emailGroup.review", { count: selected.length })}
            </Button>
          </>}
        </div>
      )}
      {error ? <AlertMessage variant="error">{getErrorMessage(error)}</AlertMessage>
        : loading ? <SpinnerBlock />
        : rows.length === 0 ? <p className="text-sm">{t("autologin.emailGroup.empty")}</p>
        : (
          <ul className="divide-y rounded-xl border bg-card">
            {rows.map((account) => {
              const id = account.emailRecoveryAccountId;
              const target = byId.get(id);
              const waiting = isRunning(account);
              return (
                <li key={account.n} className="flex flex-wrap items-center justify-between gap-3 p-3 sm:p-4">
                  <div className="flex min-w-0 items-center gap-3">
                    {target && <Checkbox aria-label={t("autologin.emailGroup.select", { n: account.n })}
                      checked={checked.has(id)} disabled={busy}
                      onCheckedChange={(value) => setPicked(value === true ? [...selected, target] : selected.filter((item) => item.accountId !== id))} />}
                    <div className="min-w-0 space-y-1">
                      <div className="font-mono text-xs text-muted-foreground">acc{account.n}</div>
                      <div className={cn("break-all text-sm font-medium", blurred && "privacy-blur")}>{account.email || account.label}</div>
                      {waiting && <p className="text-xs text-muted-foreground">{t("autologin.emailGroup.waiting")}</p>}
                    </div>
                  </div>
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    {waiting ? (
                      <Button size="sm" variant="outline" disabled={busy} onClick={() => onCancel(account.n)}>
                        {t("autologin.emailGroup.stop")}
                      </Button>
                    ) : (
                      <>
                        <Button size="sm" disabled={busy} onClick={() => onRecover(id, "reauth")}>
                          {t("autologin.emailGroup.verify")}
                        </Button>
                        <Button size="sm" variant="outline" className="text-destructive" disabled={busy} onClick={() => onRecover(id, "remove")}>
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
      {review && <PoolRemovalDialog targets={review} eligible={eligible} revalidate={revalidate}
        onClose={() => setReview(null)} onRemoved={(ids) => setPicked((current) => current.filter((target) => !ids.includes(target.accountId)))} />}
    </section>
  );
}
