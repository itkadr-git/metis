import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { confirmGeminiSource, geminiError, geminiSourceFailure, previewGeminiSource } from "@/features/provider-accounts/gemini-browser-api";
import { ApiError } from "@/lib/api-client";
import { server } from "@/test/mocks/server";

const base = "/api/provider-accounts/gemini/auth/source";
const flow = "a".repeat(43);
const expected = { label: "Первый", billing: "free_tier", model: "gemini/flash" } as const;
const preview = { ...expected, ref: "x".repeat(43) };

describe("Gemini source contract", () => {
  it.each([
    { label: "Другой" }, { billing: "paid_api" }, { model: "gemini/pro" }, { model: "flash" },
    { ref: "x" }, { ref: flow }, { id: "private-marker" },
  ])("rejects a changed preview %o", async (change) => {
    server.use(http.post(`${base}/preview`, () => HttpResponse.json({ ...preview, ...change })));
    await expect(previewGeminiSource(flow, expected, new AbortController().signal)).rejects.toThrow("Invalid Gemini preview");
  });

  it.each([{ model: "gemini/pro" }, { status: "success" }, { id: "private-marker" }])(
    "rejects an unconfirmed setup %o", async (change) => {
      server.use(http.post(`${base}/confirm`, () => HttpResponse.json({ status: "prepared", model: expected.model, ...change })));
      await expect(confirmGeminiSource(preview.ref, expected.model, new AbortController().signal)).rejects.toThrow("Invalid Gemini setup");
    },
  );

  it.each([
    ["gemini_source_assigned", "sourceAssigned", true], ["gemini_source_disabled", "sourceDisabled", true],
    ["gemini_source_conflict", "sourceConflict", true], ["gemini_source_offer_expired", "sourceExpired", false],
    ["gemini_source_unavailable", "sourceUnavailable", true], ["gemini_model_unavailable", "sourceChanged", false],
    ["gemini_api_not_approved", "sourceChanged", false], ["gemini_project_changed", "sourceChanged", false],
    ["gemini_session_changed", "session", false], ["private-code", "sourceUnknown", false],
  ])("uses fixed recovery for %s", (code, key, retry) => {
    expect(geminiSourceFailure(refusal(code), "confirm")).toEqual({ message: `providerAccounts.gemini.${key}`, retry });
  });
});

function refusal(code: string) {
  return new ApiError({ status: 409, code, message: "private-marker", details: { reason: "private-detail" } });
}

describe("Gemini operator guidance", () => {
  it.each([
    ["gemini_project_denied", "projectDenied"],
    ["gemini_project_changed", "changed"],
    ["gemini_owner_mismatch", "owner"],
    ["gemini_model_unavailable", "modelMissing"],
    ["gemini_session_changed", "session"],
    ["gemini_grant_rejected", "grantRejected"],
    ["gemini_owner_route_required", "route"],
    ["gemini_owner_exchange_failed", "exchange"],
    ["gemini_owner_verification_failed", "verification"],
    ["gemini_owner_key_invalid", "verification"],
    ["gemini_owner_identity_invalid", "verification"],
    ["gemini_owner_grant_invalid", "exchange"],
    ["gemini_api_not_approved", "approval"],
    ["gemini_approval_unavailable", "approval"],
    ["gemini_catalog_unavailable", "catalog"],
    ["model_source_unreachable", "connection"],
    ["model_source_timeout", "timeout"],
    ["gemini_owner_timeout", "timeout"],
    ["gemini_rate_limited", "throttled"],
    ["gemini_quota_exhausted", "quota"],
    ["gemini_owner_scope_unexpected", "scope"],
    ["gemini_owner_scope_missing", "scope"],
    ["gemini_identity_conflict", "conflict"],
  ])("maps %s to a fixed action", (code, key) => {
    expect(geminiError(refusal(code), "poll")).toBe(`providerAccounts.gemini.${key}`);
  });

  it.each([refusal("__proto__"), refusal("private-code"), refusal("timeout"), new Error("private-marker")])(
    "keeps an unknown failure specific to the current stage",
    (error) => {
      expect(geminiError(error, "projects")).toBe("providerAccounts.gemini.unavailable");
      expect(geminiError(error, "start")).toBe("providerAccounts.gemini.startFailed");
      expect(geminiError(error, "poll")).toBe("providerAccounts.gemini.failed");
    },
  );
});
