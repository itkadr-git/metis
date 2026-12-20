import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import {
  deleteProviderAccount,
  listProviderAccounts,
  listProviderActivations,
  onboardCursorAccount,
  onboardProviderAccount,
  setProviderAccountState,
} from "@/features/provider-accounts/api";
import type {
  CursorAccountOnboardRequest,
  ProviderAccountOnboardRequest,
  ProviderAccountState,
} from "@/features/provider-accounts/schemas";

/** Shared invalidation root: lifecycle rows and the activation badge list refresh together. */
export function invalidateProviderAccounts(queryClient: ReturnType<typeof useQueryClient>) {
  return queryClient.invalidateQueries({ queryKey: ["provider-accounts"] });
}

export function useProviderAccounts(provider: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["provider-accounts", "list", provider],
    queryFn: () => listProviderAccounts(provider ?? undefined),
    enabled,
    select: (data) => data.accounts,
  });
}

/**
 * Read-only activation axis (`antigravity_account_activation`, `antigravity_promo`),
 * one flat list grouped by (provider, accountKey) at render time. The query key
 * sits under the shared `provider-accounts` prefix, so every lifecycle
 * invalidation - including the post-mutation ones below - refreshes it too.
 */
export function useProviderActivations(enabled: boolean) {
  return useQuery({
    queryKey: ["provider-accounts", "activations"],
    queryFn: () => listProviderActivations(),
    enabled,
    select: (data) => data.activations,
  });
}

export function useProviderAccountMutations() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  const onboardMutation = useMutation({
    mutationFn: (payload: ProviderAccountOnboardRequest) => onboardProviderAccount(payload),
    onSuccess: (data) => {
      toast.success(
        data.created
          ? t("providerAccounts.toasts.onboarded")
          : t("providerAccounts.toasts.reimported"),
      );
      void invalidateProviderAccounts(queryClient);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("providerAccounts.toasts.onboardFailed"));
    },
  });

  const deleteMutation = useMutation({
    mutationFn: ({ provider, accountKey }: { provider: string; accountKey: string }) =>
      deleteProviderAccount(provider, accountKey),
    onSuccess: (data) => {
      toast.success(
        data.removed
          ? t("providerAccounts.toasts.deleted")
          : t("providerAccounts.toasts.deleteAbsent"),
      );
      void invalidateProviderAccounts(queryClient);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("providerAccounts.toasts.deleteFailed"));
    },
  });

  const stateMutation = useMutation({
    mutationFn: ({
      provider,
      accountKey,
      state,
    }: {
      provider: string;
      accountKey: string;
      state: ProviderAccountState;
    }) => setProviderAccountState(provider, accountKey, state),
    onSuccess: (data) => {
      toast.success(
        data.changed
          ? t("providerAccounts.toasts.stateChanged")
          : t("providerAccounts.toasts.stateUnchanged"),
      );
      void invalidateProviderAccounts(queryClient);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("providerAccounts.toasts.stateFailed"));
    },
  });

  /** The dedicated Cursor exchange-once flow; toasts and invalidation match the generic onboard. */
  const cursorOnboardMutation = useMutation({
    mutationFn: (payload: CursorAccountOnboardRequest) => onboardCursorAccount(payload),
    onSuccess: (data) => {
      toast.success(
        data.created
          ? t("providerAccounts.toasts.onboarded")
          : t("providerAccounts.toasts.reimported"),
      );
      void invalidateProviderAccounts(queryClient);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("providerAccounts.toasts.onboardFailed"));
    },
  });

  return { onboardMutation, cursorOnboardMutation, deleteMutation, stateMutation };
}
