import { CircleAlert, ExternalLink, Info, Loader2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAntigravityPromoActions } from "@/features/provider-accounts/hooks/use-antigravity-actions";
import {
  isAntigravityPromoSuccess,
  type ProviderAccountPromoResponse,
} from "@/features/provider-accounts/schemas";
import { getErrorMessageOrNull } from "@/utils/errors";

/** Matches the backend's bounded optional campaign reference. */
const CAMPAIGN_REFERENCE_MAX_LENGTH = 256;

type ProviderAccountPromoDialogProps = {
  open: boolean;
  accountKey: string;
  onOpenChange: (open: boolean) => void;
  /** Runs once the promo reaches an activated state; the section closes the dialog. */
  onActivated: () => void;
};

function promoSuccessToastKey(outcome: string): string {
  return outcome === "already_activated"
    ? "providerAccounts.promo.toasts.already_activated"
    : "providerAccounts.promo.toasts.activated";
}

/**
 * Operator-assisted promo flow for one Antigravity account. Nothing runs
 * before an operator action: start fires only on the start click, and the
 * official plans URL from the start response renders as an external link the
 * operator follows themselves -- the dashboard never opens pages on its own
 * and never stores cookies or payment material. Completion requires the
 * explicit confirmation naming this account, carries the optional bounded
 * campaign reference, and reports typed outcomes: `activated` and
 * `already_activated` are the only successes, `entitlement_pending` keeps the
 * dialog pending with re-completion allowed without a new start, and every
 * other typed outcome or safe error envelope renders as a non-success notice.
 */
export function ProviderAccountPromoDialog({
  open,
  accountKey,
  onOpenChange,
  onActivated,
}: ProviderAccountPromoDialogProps) {
  const { t } = useTranslation();
  const { startMutation, completeMutation } = useAntigravityPromoActions();
  const [plansUrl, setPlansUrl] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [campaignReference, setCampaignReference] = useState("");
  const [outcomeNotice, setOutcomeNotice] = useState<string | null>(null);

  const started = plansUrl !== null;
  const campaignReferenceTrimmed = campaignReference.trim();
  const campaignReferenceTooLong =
    campaignReferenceTrimmed.length > CAMPAIGN_REFERENCE_MAX_LENGTH;
  const errorMessage =
    getErrorMessageOrNull(startMutation.error, t("providerAccounts.promo.startFailed")) ??
    getErrorMessageOrNull(completeMutation.error, t("providerAccounts.promo.completeFailed"));

  async function handleStart() {
    setOutcomeNotice(null);
    let result: ProviderAccountPromoResponse;
    try {
      result = await startMutation.mutateAsync(accountKey);
    } catch {
      // The safe error renders from startMutation.error below.
      return;
    }
    if (isAntigravityPromoSuccess(result.outcome)) {
      toast.success(t(promoSuccessToastKey(result.outcome)));
      onActivated();
      return;
    }
    if (result.plansUrl) {
      setPlansUrl(result.plansUrl);
      return;
    }
    setOutcomeNotice(result.outcome);
  }

  async function handleComplete() {
    setOutcomeNotice(null);
    let result: ProviderAccountPromoResponse;
    try {
      result = await completeMutation.mutateAsync({
        accountKey,
        payload: {
          confirmed: true,
          campaignReference: campaignReferenceTrimmed ? campaignReferenceTrimmed : undefined,
        },
      });
    } catch {
      // The safe error renders from completeMutation.error below.
      return;
    }
    if (isAntigravityPromoSuccess(result.outcome)) {
      toast.success(t(promoSuccessToastKey(result.outcome)));
      onActivated();
      return;
    }
    // entitlement_pending and every typed refusal keep the dialog open on the
    // pending flow; the operator can confirm again without a new start.
    setOutcomeNotice(result.outcome);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent data-testid="provider-account-promo-dialog">
        <DialogHeader>
          <DialogTitle>{t("providerAccounts.promo.title")}</DialogTitle>
          {started ? null : (
            <DialogDescription>{t("providerAccounts.promo.description")}</DialogDescription>
          )}
        </DialogHeader>

        {started ? (
          <div className="space-y-3 text-sm">
            <ol className="list-inside list-decimal space-y-1 text-xs text-muted-foreground">
              <li>{t("providerAccounts.promo.steps.open")}</li>
              <li>{t("providerAccounts.promo.steps.activate")}</li>
              <li>{t("providerAccounts.promo.steps.confirm")}</li>
            </ol>

            <div className="space-y-1.5">
              <p className="text-xs font-medium text-muted-foreground">
                {t("providerAccounts.promo.plansHeading")}
              </p>
              <div className="flex min-w-0 items-center gap-2 overflow-hidden rounded-lg border bg-muted/20 px-3 py-2">
                <a
                  data-testid="provider-account-promo-plans-link"
                  href={plansUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="flex min-w-0 items-center gap-1.5 text-sm font-medium underline underline-offset-2"
                >
                  <ExternalLink className="h-3.5 w-3.5 shrink-0" />
                  {t("providerAccounts.promo.openPlans")}
                </a>
                <p className="min-w-0 flex-1 truncate break-all font-mono text-xs text-muted-foreground">
                  {plansUrl}
                </p>
              </div>
            </div>

            <div className="flex items-start gap-2">
              <Checkbox
                id="provider-account-promo-confirm"
                data-testid="provider-account-promo-confirm"
                checked={confirmed}
                onCheckedChange={(checked) => setConfirmed(checked === true)}
              />
              <Label
                htmlFor="provider-account-promo-confirm"
                className="text-sm font-normal leading-5"
              >
                {t("providerAccounts.promo.confirmLabel", { accountKey })}
              </Label>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="provider-account-promo-campaign">
                {t("providerAccounts.promo.campaignLabel")}
              </Label>
              <Input
                id="provider-account-promo-campaign"
                data-testid="provider-account-promo-campaign"
                value={campaignReference}
                maxLength={CAMPAIGN_REFERENCE_MAX_LENGTH}
                onChange={(event) => setCampaignReference(event.target.value)}
                autoComplete="off"
              />
            </div>
          </div>
        ) : null}

        {outcomeNotice === "entitlement_pending" ? (
          <div
            data-testid="provider-account-promo-pending"
            className="flex items-start gap-2 rounded-lg border bg-muted/30 px-3 py-3 text-sm"
          >
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
            <p>{t("providerAccounts.promo.outcome.entitlement_pending")}</p>
          </div>
        ) : outcomeNotice ? (
          <div
            data-testid="provider-account-promo-outcome"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-3 text-sm text-destructive"
          >
            <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p>
              {t(`providerAccounts.promo.outcome.${outcomeNotice}`, {
                defaultValue: outcomeNotice,
              })}
            </p>
          </div>
        ) : null}

        {errorMessage ? (
          <div
            data-testid="provider-account-promo-error"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-3 text-sm text-destructive"
          >
            <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p>{errorMessage}</p>
          </div>
        ) : null}

        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            className="cursor-pointer disabled:cursor-not-allowed"
            onClick={() => onOpenChange(false)}
          >
            {t("common.cancel")}
          </Button>
          {started ? (
            <Button
              type="button"
              data-testid="provider-account-promo-complete"
              className="cursor-pointer disabled:cursor-not-allowed"
              disabled={!confirmed || completeMutation.isPending || campaignReferenceTooLong}
              onClick={() => void handleComplete()}
            >
              {completeMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {t("providerAccounts.promo.complete")}
            </Button>
          ) : (
            <Button
              type="button"
              data-testid="provider-account-promo-start"
              className="cursor-pointer disabled:cursor-not-allowed"
              disabled={startMutation.isPending}
              onClick={() => void handleStart()}
            >
              {startMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {t("providerAccounts.promo.start")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
