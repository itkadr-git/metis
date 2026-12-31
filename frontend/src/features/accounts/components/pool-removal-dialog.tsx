import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { deleteAccount } from "@/features/accounts/api";
import { invalidateAccountRelatedQueries } from "@/features/accounts/query-invalidation";
import { hasPermission, useAuthStore, usePermission } from "@/features/auth/hooks/use-auth";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { ApiError } from "@/lib/api-client";
import { normalizeStatus } from "@/utils/account-status";

export type PoolRemovalTarget = { accountId: string; label: string; status: string; storedStatus?: string };

type PoolRemovalDialogProps = {
  targets: readonly PoolRemovalTarget[];
  eligible: readonly PoolRemovalTarget[];
  onClose: () => void;
  onRemoved: (ids: string[]) => void;
  revalidate?: () => Promise<readonly PoolRemovalTarget[]>;
};

type Outcome = "removed" | "skipped" | "unconfirmed";
type Phase = "review" | "checking" | "removing" | "done";

function indexTargets(targets: readonly PoolRemovalTarget[]) {
  return new Map(targets.map((target) => [target.accountId, target]));
}

function matches(target: PoolRemovalTarget, candidates: ReadonlyMap<string, PoolRemovalTarget>) {
  const candidate = candidates.get(target.accountId);
  return candidate?.status === target.status && candidate.label === target.label
    && candidate.storedStatus === target.storedStatus;
}

export function PoolRemovalDialog({ targets, eligible, onClose, onRemoved, revalidate }: PoolRemovalDialogProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const canWrite = usePermission("accounts:write");
  const blurred = usePrivacyStore((state) => state.blurred);
  const [reviewed] = useState(() => [...indexTargets(targets.map((target) => ({ ...target }))).values()]
    .sort((a, b) => a.accountId < b.accountId ? -1 : a.accountId > b.accountId ? 1 : 0));
  const [phase, setPhase] = useState<Phase>("review");
  const [outcomes, setOutcomes] = useState<ReadonlyMap<string, Outcome>>(new Map());
  const started = useRef(false);
  const dismissed = useRef(false);
  const mounted = useRef(false);
  const liveEligible = useMemo(() => indexTargets(eligible), [eligible]);
  const latest = useRef({ eligible: liveEligible, onRemoved });
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useLayoutEffect(() => {
    latest.current = { eligible: liveEligible, onRemoved };
  }, [liveEligible, onRemoved]);

  const available = (target: PoolRemovalTarget) => canWrite && matches(target, liveEligible);
  const removable = reviewed.some(available);
  const total = reviewed.length;
  const removedCount = Array.from(outcomes.values()).filter((value) => value === "removed").length;

  const confirm = async () => {
    if (started.current || dismissed.current || !removable || !hasPermission(useAuthStore.getState().permissions, "accounts:write")) return;
    started.current = true;
    setPhase(revalidate ? "checking" : "removing");
    const results = new Map<string, Outcome>();
    let revoked = false;
    const unsubscribe = useAuthStore.subscribe(({ permissions }) => {
      if (!hasPermission(permissions, "accounts:write")) revoked = true;
    });
    const isOpen = () => mounted.current && !dismissed.current;
    try {
      let fresh: ReadonlyMap<string, PoolRemovalTarget> | undefined;
      if (revalidate) {
        try {
          fresh = indexTargets(await revalidate());
        } catch {
          fresh = new Map();
        }
      }
      if (!isOpen()) return;
      setPhase("removing");
      for (const target of reviewed) {
        if (!isOpen()) break;
        const { accountId, status } = target;
        if (revoked || !matches(target, liveEligible) || !matches(target, latest.current.eligible) || (fresh && !matches(target, fresh))) {
          results.set(accountId, "skipped");
          continue;
        }
        try {
          const response = await deleteAccount(accountId, false, target.storedStatus ?? status);
          results.set(accountId, response.status === "deleted" ? "removed" : "unconfirmed");
        } catch (error) {
          if (error instanceof ApiError && (error.status === 401 || error.status === 403)) revoked = true;
          results.set(accountId, error instanceof ApiError && error.status === 409 ? "skipped" : "unconfirmed");
        }
      }
      if (isOpen()) {
        setOutcomes(results);
        setPhase("done");
        latest.current.onRemoved(reviewed.filter(({ accountId }) => results.get(accountId) === "removed").map(({ accountId }) => accountId));
      }
    } finally {
      unsubscribe();
      if (results.size > 0) invalidateAccountRelatedQueries(queryClient);
    }
  };

  return (
    <AlertDialog open onOpenChange={(open) => {
      if (!open && phase !== "removing") {
        dismissed.current = true;
        onClose();
      }
    }}>
      <AlertDialogContent className="flex max-h-[calc(100dvh-2rem)] min-w-0 flex-col overflow-y-auto p-4 sm:p-6">
        <AlertDialogHeader>
          <AlertDialogTitle>{t("accounts.bulk.title", { count: total })}</AlertDialogTitle>
          <AlertDialogDescription>{t("accounts.bulk.description")}</AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="max-h-[45dvh] min-h-0 overflow-y-auto overscroll-contain rounded-md border text-sm divide-y" tabIndex={0} aria-label={t("accounts.bulk.title", { count: total })}>
          {reviewed.map((target) => {
            const outcome = phase === "done" ? outcomes.get(target.accountId) : available(target) ? undefined : "skipped";
            return (
              <li key={target.accountId} className="min-w-0 px-3 py-2 [overflow-wrap:anywhere]">
                {!blurred && target.label !== target.accountId ? <div className="font-medium">{target.label}</div> : null}
                <div className="text-xs text-muted-foreground"><span className="font-mono">{target.accountId}</span>{" · "}{t(`common.status.${normalizeStatus(target.status)}`)}</div>
                {outcome ? <div>{t(`accounts.bulk.${outcome}`)}</div> : null}
              </li>
            );
          })}
        </ul>
        <div role="status" className="text-sm">
          {phase === "checking" || phase === "removing" ? t("accounts.bulk.working") : null}
          {phase === "done" ? t("accounts.bulk.result", { removed: removedCount, unresolved: total - removedCount }) : null}
        </div>
        <AlertDialogFooter className="flex-wrap [&_button]:h-auto [&_button]:min-h-9 [&_button]:whitespace-normal">
          <AlertDialogCancel disabled={phase === "removing"}>{phase === "done" ? t("accounts.bulk.close") : t("common.cancel")}</AlertDialogCancel>
          {phase !== "done" ? (
            <Button type="button" variant="destructive" disabled={phase !== "review" || !removable} onClick={() => void confirm()}>
              {t("accounts.bulk.confirm")}
            </Button>
          ) : null}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
