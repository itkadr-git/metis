import {
  PROVIDER_ACTIVATION_PROGRAMS,
  type ProviderActivation,
  type ProviderActivationProgram,
} from "@/features/provider-accounts/schemas";

/** Stable per-row identity, shared with the accounts table (`provider:accountKey`). */
export function activationGroupKey(provider: string, accountKey: string): string {
  return `${provider}:${accountKey}`;
}

/** One account's known activation records, at most one per declared program. */
export type AccountActivationStates = Partial<
  Record<ProviderActivationProgram, ProviderActivation>
>;

const KNOWN_PROGRAMS: readonly string[] = PROVIDER_ACTIVATION_PROGRAMS;

/**
 * Group the flat activation list by (provider, accountKey). Records for
 * undeclared future programs are ignored so the badge row stays stable, and a
 * duplicated program keeps the last record, matching repository upserts.
 * Grouping is provider-agnostic; whether a provider shows Antigravity
 * activation badges at all is a render-time decision.
 */
export function groupActivationsByAccount(
  activations: ProviderActivation[],
): Map<string, AccountActivationStates> {
  const groups = new Map<string, AccountActivationStates>();
  for (const activation of activations) {
    if (!KNOWN_PROGRAMS.includes(activation.program)) {
      continue;
    }
    const program = activation.program as ProviderActivationProgram;
    const key = activationGroupKey(activation.provider, activation.accountKey);
    groups.set(key, { ...groups.get(key), [program]: activation });
  }
  return groups;
}
