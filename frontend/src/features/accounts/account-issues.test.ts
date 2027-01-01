import { describe, expect, it } from "vitest";

import { codexReasons, providerReasons, selectIssueRows } from "@/features/accounts/account-issues";
import { createAccountSummary, createProviderAccount } from "@/test/mocks/factories";

const today = "2027-01-01";

describe("current account issues", () => {
  it("matches the stored Codex lifecycle and the UTC expiry boundary independently of displayed quota", () => {
    const row = createAccountSummary({ storedStatus: "rate_limited", status: "quota_exceeded", subscriptionExpiresOn: today });
    expect(codexReasons(row, today)).toEqual(["limited", "quota"]);
    expect(codexReasons(row, "2027-01-02")).toEqual(["limited", "quota", "expired"]);
    expect(codexReasons({ ...row, storedStatus: "active", status: "rate_limited" }, today)).toEqual([]);
  });

  it("counts overlapping reasons once and separates different providers sharing an identifier", () => {
    const codex = [createAccountSummary({ accountId: "key", status: "deactivated", subscriptionExpiresOn: "2026-12-30" })];
    const accounts = ["cursor", "grok"].map((provider) => createProviderAccount({ provider, accountKey: "key", state: "banned" }));
    const result = selectIssueRows("all", "blocked", codex, { accounts, geminiOperatorId: null }, today);
    expect(result.counts).toMatchObject({ attention: 3, blocked: 3, expired: 1 });
    expect(result.providers).toHaveLength(2);
    expect(result.codexRows).toHaveLength(1);
  });

  it("does not infer setup from a hidden Gemini record or reuse it for another provider", () => {
    const row = createProviderAccount({ provider: "gemini", accountKey: `gemini-api-${"a".repeat(32)}`,
      geminiSetup: { label: "Example", billing: "free_tier", status: "not_configured", models: [] } });
    expect(providerReasons(row, true)).toEqual(["source"]);
    expect(providerReasons(row, false)).toEqual([]);
    expect(providerReasons({ ...row, accountKey: "legacy" }, true)).toEqual([]);
    expect(providerReasons({ ...row, provider: "antigravity" }, true)).toEqual([]);
  });

  it("separates Gemini project denial from a rejected grant without counting hidden details", () => {
    const accounts = (["grant_rejected", "project_denied"] as const).map((status, i) => createProviderAccount({
      provider: "gemini", accountKey: `gemini-api-${String(i).repeat(32)}`, state: "active",
      geminiSetup: { label: "Example", billing: "free_tier", status, models: [] },
    }));
    const inventory = { accounts, geminiOperatorId: "operator" };
    const selected = selectIssueRows("gemini", "source", [], inventory, today);
    expect(selected.counts).toMatchObject({ attention: 2, reauth: 1, source: 1 });
    expect(selected.providers).toEqual([accounts[1]]);
    expect(selectIssueRows("gemini", "reauth", [], inventory, today).providers).toEqual([accounts[0]]);
    expect(selectIssueRows("gemini", "attention", [], { accounts, geminiOperatorId: null }, today).providers).toEqual([]);
  });

  it.each(["paused", "retired", "unknown"])('ignores inactive setup for %s accounts', (state) => {
    expect(providerReasons(createProviderAccount({ state, sourceSetup: {
      status: "reauth_required", models: [], sourceId: null, lastSuccessAt: null,
    } }), true)).toEqual([]);
  });

  it("keeps Grok progress groups outside manual attention and ignores stale progress", () => {
    const accounts = (["renewing", "retry"] as const).map((accessRecovery) => createProviderAccount({
      provider: "grok", accountKey: accessRecovery, sourceSetup: {
        status: "syncing", accessRecovery, sourceId: null, models: [], lastSuccessAt: null,
      },
    }));
    accounts.push({ ...accounts[0], accountKey: "paused", state: "paused" },
      { ...accounts[0], accountKey: "rejected", state: "reauth_required" },
      { ...accounts[0], accountKey: "other", provider: "cursor" });
    for (const [issue, name] of [["renewing", "renewing"], ["retry", "retry"], ["attention", "rejected"]] as const) {
      const { providers, counts } = selectIssueRows("all", issue, [], { accounts, geminiOperatorId: null }, today);
      expect(counts).toMatchObject({ attention: 1, reauth: 1, renewing: 1, retry: 1, source: 0 });
      expect(providers?.map((row) => row.accountKey)).toEqual([name]);
    }
  });

  it.each(["syncing", "configured"] as const)("keeps %s out of setup issues", (status) => {
    expect(providerReasons(createProviderAccount({ sourceSetup: {
      status, models: ["grok/example"], sourceId: "source", lastSuccessAt: null,
    } }), false)).toEqual([]);
  });
});
