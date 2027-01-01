import { useAuthStore, usePermission } from "@/features/auth/hooks/use-auth";
import { useProviderAccounts } from "@/features/provider-accounts/hooks/use-provider-accounts";
import { CURSOR_PROVIDER_KEY, GROK_PROVIDER_KEY, PROVIDER_ACCOUNT_PROVIDERS } from "@/features/provider-accounts/schemas";

export type AccountScope = "all" | "codex" | (typeof PROVIDER_ACCOUNT_PROVIDERS)[number]["value"];

export function accountScope(value: string | null): AccountScope {
  if (value === "codex") return value;
  return PROVIDER_ACCOUNT_PROVIDERS.find(({ value: provider }) => value === provider)?.value ?? "all";
}

export function useCanReadProviderInventory() {
  const admin = useAuthStore((state) =>
    state.authenticated && state.initialized && state.role === "admin" &&
    (!state.user || (state.user.role.kind === "preset" && state.user.role.slug === "admin")),
  );
  return usePermission("conversations:read") && admin;
}

export function useProviderInventory() {
  const canRead = useCanReadProviderInventory();
  const canWrite = usePermission("accounts:write") && canRead;
  const query = useProviderAccounts(null, canRead);
  const data = canRead && query.isSuccess && !query.error ? query.data : undefined;
  const operatorId = useAuthStore((state) =>
    state.authMode === "standard" && state.canWrite && state.permissions.includes("accounts:write:all") &&
    state.permissions.includes("conversations:read:all") && !state.mustChangePassword && !state.totpEnrollmentRequired
      ? state.user?.id ?? null : null,
  );
  const geminiOperatorId = data?.geminiOnboarding === true ? operatorId : null;
  const offersOnboarding = (provider: string) => provider === GROK_PROVIDER_KEY || provider === CURSOR_PROVIDER_KEY ||
    (provider === "gemini" && !!geminiOperatorId);
  return { canRead, canWrite, accounts: data?.accounts, error: canRead ? query.error : null, refetch: query.refetch,
    geminiOperatorId, offersOnboarding };
}

export type ProviderInventory = ReturnType<typeof useProviderInventory>;
