import { describe, expect, it } from "vitest";

import {
  activationGroupKey,
  groupActivationsByAccount,
} from "@/features/provider-accounts/activations";
import type { ProviderActivation } from "@/features/provider-accounts/schemas";

function activation(overrides: Partial<ProviderActivation> = {}): ProviderActivation {
  return {
    provider: "antigravity",
    accountKey: "acct-1",
    program: "antigravity_promo",
    state: "activated",
    createdAt: "2026-01-02T03:04:05Z",
    updatedAt: "2026-01-02T03:04:05Z",
    ...overrides,
  };
}

describe("groupActivationsByAccount", () => {
  it("groups records by provider plus accountKey with one slot per program", () => {
    const groups = groupActivationsByAccount([
      activation({ accountKey: "acct-1", program: "antigravity_promo", state: "activated" }),
      activation({
        accountKey: "acct-2",
        program: "antigravity_account_activation",
        state: "pending",
      }),
    ]);

    expect(groups.size).toBe(2);
    expect(groups.get("antigravity:acct-1")?.antigravity_promo?.state).toBe("activated");
    expect(groups.get("antigravity:acct-2")?.antigravity_account_activation?.state).toBe("pending");
  });

  it("keeps the same accountKey on different providers in separate groups", () => {
    const groups = groupActivationsByAccount([
      activation({ provider: "antigravity", accountKey: "shared-key", state: "activated" }),
      activation({ provider: "grok", accountKey: "shared-key", state: "failed" }),
    ]);

    expect(groups.get("antigravity:shared-key")?.antigravity_promo?.state).toBe("activated");
    expect(groups.get("grok:shared-key")?.antigravity_promo?.state).toBe("failed");
  });

  it("keeps the two program states independent on one account", () => {
    const groups = groupActivationsByAccount([
      activation({ program: "antigravity_account_activation", state: "activated" }),
      activation({ program: "antigravity_promo", state: "revoked" }),
    ]);

    const account = groups.get("antigravity:acct-1");
    expect(account?.antigravity_account_activation?.state).toBe("activated");
    expect(account?.antigravity_promo?.state).toBe("revoked");
  });

  it("keeps the last record for a duplicated program", () => {
    const groups = groupActivationsByAccount([
      activation({ program: "antigravity_promo", state: "pending" }),
      activation({ program: "antigravity_promo", state: "activated" }),
    ]);

    expect(groups.get("antigravity:acct-1")?.antigravity_promo?.state).toBe("activated");
  });

  it("ignores undeclared programs instead of rendering them", () => {
    const groups = groupActivationsByAccount([
      activation({ program: "antigravity_future_program" }),
    ]);

    expect(groups.size).toBe(0);
  });
});

describe("activationGroupKey", () => {
  it("matches the accounts table row identity", () => {
    expect(activationGroupKey("antigravity", "acct-1")).toBe("antigravity:acct-1");
  });
});
