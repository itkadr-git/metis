import { ShieldAlert, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { ACCOUNT_ISSUES, isProgress, type AccountIssue, type IssueCounts } from "@/features/accounts/account-issues";
import { cn } from "@/lib/utils";

type Props = {
  counts?: IssueCounts;
  selected?: AccountIssue;
  onChange: (value?: AccountIssue) => void;
};

export function AccountIssueFilters({ counts, selected, onChange }: Props) {
  const { t } = useTranslation();
  if (!counts && !selected) return null;
  const overlaps = counts && ACCOUNT_ISSUES
    .filter((reason) => reason !== "attention" && !isProgress(reason))
    .reduce((total, reason) => total + counts[reason], 0) > counts.attention;
  return (
    <div role="group" aria-label={t("accounts.issues.label")} className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {ACCOUNT_ISSUES.map((reason) => {
          const active = selected === reason;
          const count = counts?.[reason];
          if (!active && !count && reason !== "attention") return null;
          return (
            <Button
              key={reason}
              type="button"
              size="sm"
              variant={active ? "default" : "outline"}
              aria-pressed={active}
              disabled={!active && !count}
              data-testid={`account-issue-${reason}`}
              onClick={() => onChange(active ? undefined : reason)}
              className={cn("h-auto min-h-9 max-w-full gap-2 whitespace-normal text-xs",
                !active && !!count && !isProgress(reason) && "border-amber-500/30 bg-amber-50/60 text-amber-900 dark:bg-amber-500/5 dark:text-amber-200")}
            >
              {reason === "attention" && <ShieldAlert className="size-4" />}
              {t(`accounts.issues.${reason}`)}
              <span className="font-semibold tabular-nums">{count ?? "—"}</span>
            </Button>
          );
        })}
        {selected && (
          <Button type="button" size="sm" variant="ghost" className="h-auto min-h-9 max-w-full whitespace-normal text-xs"
            onClick={() => onChange()}>
            <X className="size-3" />{t("accounts.issues.clear")}
          </Button>
        )}
      </div>
      {!counts && <p className="text-xs text-muted-foreground">{t("accounts.issues.partial")}</p>}
      {overlaps && (
        <p className="text-xs text-muted-foreground">{t("accounts.issues.union")}</p>
      )}
      {selected && counts?.[selected] === 0 && (
        <p role="status" className="rounded-lg border border-dashed p-5 text-center text-sm text-muted-foreground">
          {t("accounts.issues.none")}
        </p>
      )}
    </div>
  );
}
