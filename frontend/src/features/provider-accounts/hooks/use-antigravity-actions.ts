import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import {
  activateAntigravityAccount,
  completeAntigravityPromo,
  startAntigravityPromo,
} from "@/features/provider-accounts/api";
import {
  invalidateProviderAccounts,
} from "@/features/provider-accounts/hooks/use-provider-accounts";
import {
  isAntigravityActivationSuccess,
  type ProviderAccountPromoCompleteRequest,
} from "@/features/provider-accounts/schemas";

function activationToastKey(outcome: string): string {
  return outcome === "already_activated"
    ? "providerAccounts.antigravity.activation.toasts.already_activated"
    : "providerAccounts.antigravity.activation.toasts.activated";
}

/**
 * Row-level account activation for one Antigravity account. `activated` and
 * `already_activated` are the only successes; every typed pending or refusal
 * outcome surfaces as a warning naming the outcome -- never as a success --
 * and each answered request refreshes the activation badges through the
 * shared provider-account invalidation.
 */
export function useAntigravityAccountActivation() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (accountKey: string) => activateAntigravityAccount(accountKey),
    onSuccess: (data) => {
      void invalidateProviderAccounts(queryClient);
      if (isAntigravityActivationSuccess(data.outcome)) {
        toast.success(t(activationToastKey(data.outcome)));
        return;
      }
      toast.warning(
        t(`providerAccounts.antigravity.activationOutcome.${data.outcome}`, {
          defaultValue: data.outcome,
        }),
      );
    },
    onError: (error: Error) => {
      // The safe envelope message from the backend, or a fixed fallback.
      toast.error(error.message || t("providerAccounts.antigravity.activation.failed"));
    },
  });
}

/**
 * The two promo steps behind the operator dialog. Neither mutation toasts or
 * closes anything on its own: the dialog renders the typed outcome facts
 * (including entitlement_pending's stay-pending behavior) and decides when
 * the flow succeeded. Both steps refresh the badges once answered.
 */
export function useAntigravityPromoActions() {
  const queryClient = useQueryClient();

  const startMutation = useMutation({
    mutationFn: (accountKey: string) => startAntigravityPromo(accountKey),
    onSuccess: () => {
      void invalidateProviderAccounts(queryClient);
    },
  });

  const completeMutation = useMutation({
    mutationFn: ({
      accountKey,
      payload,
    }: {
      accountKey: string;
      payload: ProviderAccountPromoCompleteRequest;
    }) => completeAntigravityPromo(accountKey, payload),
    onSuccess: () => {
      void invalidateProviderAccounts(queryClient);
    },
  });

  return { startMutation, completeMutation };
}
