import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  applyGrokCatalog,
  deleteProviderAccount,
  listProviderAccounts,
  onboardCursorAccount,
  onboardProviderAccount,
  previewGrokCatalog,
  setProviderAccountState,
} from "@/features/provider-accounts/api";
import {
  CURSOR_PROVIDER_KEY,
  type CursorAccountOnboardRequest,
  type ProviderAccountOnboardRequest,
  type ProviderAccountState,
} from "@/features/provider-accounts/schemas";

export function invalidateProviderAccounts(queryClient: ReturnType<typeof useQueryClient>) {
  return queryClient.invalidateQueries({ queryKey: ["provider-accounts"] });
}

const PROVIDER_ACCOUNT_LIST_KEY = ["provider-accounts", "list"] as const;

export function invalidateProviderModelQueries(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: ["model-sources", "list"] });
  void queryClient.invalidateQueries({ queryKey: ["api-keys", "list"] });
  void queryClient.invalidateQueries({ queryKey: ["models"] });
}

export function invalidateCursorSetupQueries(queryClient: ReturnType<typeof useQueryClient>) {
  invalidateProviderModelQueries(queryClient);
  void invalidateProviderAccounts(queryClient);
}

export function useGrokCatalogPreview(accountKey: string, sourceId?: string) {
  return useQuery({
    queryKey: ["grok-catalog-preview", accountKey, sourceId],
    queryFn: ({ signal }) => previewGrokCatalog(accountKey, sourceId, signal),
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  });
}

export function useGrokCatalogApply() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  return useMutation({
    mutationFn: applyGrokCatalog,
    retry: false,
    gcTime: 0,
    onSuccess: (sourceSetup) => {
      if (sourceSetup.status === "configured") toast.success(t("providerAccounts.grokReview.saved"));
      else toast.warning(t("providerAccounts.grokSetup.status.review_required"));
    },
    onSettled: () => {
      invalidateProviderModelQueries(queryClient);
      return invalidateProviderAccounts(queryClient);
    },
  });
}

export function useProviderAccounts(provider: string | null, enabled: boolean, options: { refreshOnMount?: boolean } = {}) {
  const operatorId = useAuthStore((state) => state.user?.id ?? null);
  return useQuery({
    queryKey: [...PROVIDER_ACCOUNT_LIST_KEY, provider, operatorId],
    queryFn: () => listProviderAccounts(provider ?? undefined),
    enabled,
    ...(options.refreshOnMount ? { refetchOnMount: "always" as const } : {}),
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
    onSuccess: (data, { provider }) => {
      toast.success(
        data.removed
          ? t("providerAccounts.toasts.deleted")
          : t("providerAccounts.toasts.deleteAbsent"),
      );
      if (provider === CURSOR_PROVIDER_KEY) invalidateCursorSetupQueries(queryClient);
      else void invalidateProviderAccounts(queryClient);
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
    onSuccess: (data, { provider }) => {
      toast.success(
        data.changed
          ? t("providerAccounts.toasts.stateChanged")
          : t("providerAccounts.toasts.stateUnchanged"),
      );
      if (provider === CURSOR_PROVIDER_KEY) invalidateCursorSetupQueries(queryClient);
      else void invalidateProviderAccounts(queryClient);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("providerAccounts.toasts.stateFailed"));
    },
  });

  return { onboardMutation, deleteMutation, stateMutation };
}

export function useCursorOnboard() {
  const queryClient = useQueryClient();
  const cursorOnboardMutation = useMutation({
    mutationFn: onboardCursorAccount,
    networkMode: "always",
    gcTime: 0,
    retry: false,
    onSuccess: () => invalidateCursorSetupQueries(queryClient),
  });

  async function onboardCursor(payload: CursorAccountOnboardRequest) {
    const result = await cursorOnboardMutation.mutateAsync(payload);
    cursorOnboardMutation.reset();
    const cache = queryClient.getMutationCache();
    const completed = cache.find({
      status: "success",
      predicate: (mutation) => mutation.state.variables === payload,
    });
    if (completed) cache.remove(completed);
    return result;
  }

  return { cursorOnboardMutation, onboardCursor };
}
