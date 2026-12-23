import type { ApiKey } from "@/features/api-keys/schemas";
import { grantedScope } from "@/features/auth/hooks/use-auth";
import type { GrokSourceSetup, ProviderAccount } from "@/features/provider-accounts/schemas";

type GrokGrants = { canWrite: boolean; permissions: string[] };

export function canReviewGrokCatalog({ canWrite, permissions }: GrokGrants) {
  return canWrite && grantedScope(permissions, "conversations:read") === "all"
    && grantedScope(permissions, "accounts:write") === "all";
}

export function canManageGrokAccess({ canWrite, permissions }: GrokGrants) {
  return canReviewGrokCatalog({ canWrite, permissions })
    && grantedScope(permissions, "api_keys:read") === "all"
    && grantedScope(permissions, "api_keys:assign") === "all"
    && grantedScope(permissions, "api_keys:write") === "all";
}

export type ConfiguredGrokSource = GrokSourceSetup & { status: "configured"; sourceId: string };

export function isConfiguredGrokSource(setup: GrokSourceSetup | null | undefined): setup is ConfiguredGrokSource {
  return setup?.status === "configured" && !!setup.sourceId?.trim() && setup.models.length > 0;
}

export function currentGrokSource(account: ProviderAccount | undefined) {
  return account?.provider === "grok" && account.state === "active" && isConfiguredGrokSource(account.sourceSetup)
    ? account.sourceSetup : null;
}

export function sameGrokSource(previous: ConfiguredGrokSource, current: ConfiguredGrokSource | null) {
  if (!current || previous.sourceId !== current.sourceId || previous.models.length !== current.models.length) return false;
  const models = new Set(current.models);
  return previous.models.every((model) => models.has(model));
}

export function grokKeyAccess(key: ApiKey, source: ConfiguredGrokSource) {
  if (!key.isActive) return { reason: "inactive", models: [] } as const;
  if (key.expiresAt && Date.parse(key.expiresAt) <= Date.now()) return { reason: "expired", models: [] } as const;
  const allowed = key.allowedModels?.length ? new Set(key.allowedModels) : null;
  const models = source.models.filter((model) =>
    (!allowed || allowed.has(model)) && (!key.enforcedModel || key.enforcedModel === model),
  );
  const assigned = key.sourceAssignmentScopeEnabled && key.assignedSourceIds.includes(source.sourceId);
  return { reason: models.length === 0 ? "restricted" : assigned ? "assigned" : null, models } as const;
}
