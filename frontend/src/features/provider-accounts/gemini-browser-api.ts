import { z } from "zod";

import { ApiError, get, post } from "@/lib/api-client";

const base = "/api/provider-accounts/gemini/auth";
const options = { cache: "no-store", skipStepUp: true, timeoutMs: 15_000 } as const;
const reference = z.string().regex(/^[A-Za-z0-9_-]{43}$/);
const model = z.string().regex(/^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,126}[A-Za-z0-9])?$/).refine((s) => !s.includes(".."));
const project = z.strictObject({
  ref: reference,
  label: z.string().regex(/^[\p{L}\p{N}_ .()-]{1,64}$/u).refine((s) => s.trim() === s && s.length > 0),
  billing: z.enum(["free_tier", "paid_api"]),
  models: z.array(model).min(1).max(100).refine((items) => new Set(items).size === items.length),
});
export type GeminiProject = z.infer<typeof project>;
export type GeminiRenewal = Pick<GeminiProject, "label" | "billing"> & { accountKey: string; lastRefresh: string };
const projects = z.strictObject({ projects: z.array(project).max(32) });
const start = z.strictObject({
  flowId: reference,
  authorizationUrl: z.string().max(4096).refine(isGoogleApproval),
  expiresInSeconds: z.literal(600),
});
const poll = z.discriminatedUnion("status", [
  z.strictObject({ status: z.literal("pending") }),
  z.strictObject({ status: z.literal("success"), model }),
  z.strictObject({ status: z.literal("reconnected"), model }),
]);

const sourcePreview = z.strictObject({
  ref: reference,
  label: project.shape.label,
  billing: project.shape.billing,
  model: z.string(),
});
const sourceResult = z.strictObject({ status: z.literal("prepared"), model: z.string() });
export type GeminiSourceSelection = Omit<z.infer<typeof sourcePreview>, "ref">;

export async function previewGeminiSource(flowId: string, expected: GeminiSourceSelection, signal: AbortSignal) {
  const result = sourcePreview.safeParse(await post(`${base}/source/preview`, z.unknown(), {
    ...options, signal, body: { flowId },
  }));
  if (!result.success || result.data.ref === flowId || result.data.label !== expected.label ||
      result.data.billing !== expected.billing || result.data.model !== expected.model) {
    throw new Error("Invalid Gemini preview");
  }
  return result.data.ref;
}

export async function confirmGeminiSource(ref: string, expectedModel: string, signal: AbortSignal) {
  const result = sourceResult.safeParse(await post(`${base}/source/confirm`, z.unknown(), {
    ...options, signal, body: { ref, confirmed: true },
  }));
  if (!result.success || result.data.model !== expectedModel) throw new Error("Invalid Gemini setup");
}

const refreshResult = z.strictObject({ status: z.literal("checked"), permittedModels: z.number().int().min(0).max(100) });

export async function refreshGeminiInventory(accountKey: string, ref: string) {
  const result = await post(`${base}/catalog/refresh`, z.unknown(), {
    ...options, timeoutMs: 110_000, body: { accountKey, ref, confirmed: true },
  });
  return refreshResult.parse(result).permittedModels;
}

const catalogPreview = sourcePreview.extend({ expiresInSeconds: z.literal(300) });
const catalogGrant = z.strictObject({ status: z.literal("granted"), model: z.string(), expiresInSeconds: z.literal(900) });
const catalogRevocation = z.strictObject({ status: z.literal("revoked") });

export async function previewGeminiCatalog(
  apiKeyId: string, accountKey: string, expected: GeminiSourceSelection, signal: AbortSignal,
) {
  const result = catalogPreview.safeParse(await post(`${base}/access/preview`, z.unknown(), {
    ...options, signal, body: { apiKeyId, accountKey, model: expected.model },
  }));
  if (!result.success || result.data.label !== expected.label || result.data.billing !== expected.billing ||
      result.data.model !== expected.model) throw new Error("Invalid catalog preview");
  return result.data;
}

export async function confirmGeminiCatalog(ref: string, expectedModel: string, signal: AbortSignal) {
  const result = catalogGrant.safeParse(await post(`${base}/access/confirm`, z.unknown(), {
    ...options, signal, body: { ref, confirmed: true },
  }));
  if (!result.success || result.data.model !== expectedModel) throw new Error("Invalid catalog confirmation");
}

export async function revokeGeminiCatalog(apiKeyId: string, signal: AbortSignal) {
  const result = catalogRevocation.safeParse(await post(`${base}/access/revoke`, z.unknown(), {
    ...options, signal, body: { apiKeyId, confirmed: true },
  }));
  if (!result.success) throw new Error("Invalid catalog withdrawal");
}

export function geminiSourceFailure(error: unknown, stage: "preview" | "confirm") {
  switch (error instanceof ApiError ? error.code : null) {
    case "gemini_source_offer_expired": return { message: "providerAccounts.gemini.sourceExpired", retry: false };
    case "gemini_source_assigned": return { message: "providerAccounts.gemini.sourceAssigned", retry: true };
    case "gemini_source_conflict": return { message: "providerAccounts.gemini.sourceConflict", retry: true };
    case "gemini_source_disabled": return { message: "providerAccounts.gemini.sourceDisabled", retry: true };
    case "gemini_source_unavailable": return { message: "providerAccounts.gemini.sourceUnavailable", retry: true };
    case "gemini_api_not_approved":
    case "gemini_project_changed":
    case "gemini_model_unavailable": return { message: "providerAccounts.gemini.sourceChanged", retry: false };
    case "gemini_session_changed":
    case "admin_access_required":
    case "permission_denied":
    case "read_only_access": return { message: "providerAccounts.gemini.session", retry: false };
    default: return stage === "preview"
      ? { message: "providerAccounts.gemini.sourceFailure", retry: true }
      : { message: "providerAccounts.gemini.sourceUnknown", retry: false };
  }
}

function isGoogleApproval(value: string) {
  const prefix = "https://accounts.google.com/o/oauth2/v2/auth?";
  if (location.protocol !== "https:" || !value.startsWith(prefix)) return false;
  const query = value.slice(prefix.length);
  if (/[^a-zA-Z0-9_.%+&=-]/.test(query) || query.split("&").length !== 10) return false;
  const params = new URLSearchParams(query);
  return /^[A-Za-z0-9-]{1,200}\.apps\.googleusercontent\.com$/.test(params.get("client_id") ?? "") &&
    params.get("redirect_uri") === `${location.origin}${base}/callback` &&
    params.get("response_type") === "code" && params.get("access_type") === "offline" &&
    params.get("scope") === "openid email https://www.googleapis.com/auth/generative-language.retriever" &&
    params.get("prompt") === "select_account consent" && params.get("code_challenge_method") === "S256" &&
    ["state", "nonce", "code_challenge"].every((name) => reference.safeParse(params.get(name)).success);
}

export async function geminiProjects(signal: AbortSignal, renewal?: GeminiRenewal) {
  const payload = renewal
    ? await post(`${base}/reconnect/projects`, z.unknown(), {
      ...options, signal, body: { accountKey: renewal.accountKey, lastRefresh: renewal.lastRefresh },
    })
    : await get(`${base}/projects`, z.unknown(), { ...options, signal });
  const parsed = projects.safeParse(payload);
  if (!parsed.success) throw new Error("Invalid project list");
  const items = parsed.data.projects;
  if (renewal && (items.length !== 1 || items[0].label !== renewal.label || items[0].billing !== renewal.billing)) {
    throw new Error("Invalid renewal project");
  }
  if (new Set(items.map((p) => p.ref)).size !== items.length ||
      new Set(items.map((p) => p.label.toLowerCase())).size !== items.length) throw new Error("Ambiguous projects");
  return items;
}

export function cancelGemini(flowId: string) {
  void post(`${base}/cancel`, z.unknown(), { ...options, body: { flowId } }).catch(() => undefined);
}

export async function startGemini(projectRef: string, selectedModel: string, renewal = false) {
  const payload = await post(`${base}${renewal ? "/reconnect" : ""}/start`, z.unknown(), {
    ...options, body: { projectRef, model: selectedModel, confirmed: true },
  });
  const parsed = start.safeParse(payload);
  if (parsed.success) return parsed.data;
  const claim = z.object({ flowId: reference }).safeParse(payload);
  if (claim.success) cancelGemini(claim.data.flowId);
  throw new Error("Invalid Gemini handoff");
}

export async function pollGemini(flowId: string, selectedModel: string, signal: AbortSignal, renewal = false) {
  const result = poll.safeParse(await post(`${base}/poll`, z.unknown(), {
    ...options, signal, timeoutMs: 110_000, body: { flowId },
  }));
  if (!result.success || (result.data.status !== "pending" &&
      (result.data.status !== (renewal ? "reconnected" : "success") || result.data.model !== selectedModel))) {
    throw new Error("Invalid Gemini result");
  }
  return result.data.status;
}

export function geminiError(error: unknown, stage: "projects" | "start" | "poll" | "refresh") {
  switch (error instanceof ApiError ? error.code : null) {
    case "gemini_catalog_busy": return "providerAccounts.geminiRefresh.busy";
    case "gemini_refresh_changed": return "providerAccounts.gemini.sourceChanged";
    case "gemini_session_changed":
    case "admin_access_required":
    case "permission_denied":
    case "read_only_access": return "providerAccounts.gemini.session";
    case "gemini_reconnect_unavailable": return "providerAccounts.gemini.reconnectUnavailable";
    case "gemini_owner_route_required": return "providerAccounts.gemini.route";
    case "gemini_owner_denied": return "providerAccounts.gemini.denied";
    case "gemini_owner_busy": return "providerAccounts.gemini.busy";
    case "gemini_owner_scope_missing":
    case "gemini_owner_scope_unexpected": return "providerAccounts.gemini.scope";
    case "gemini_owner_attempt_invalid":
    case "gemini_owner_attempt_expired":
    case "gemini_grant_expired":
    case "gemini_flow_expired": return "providerAccounts.gemini.expired";
    case "gemini_project_required":
    case "gemini_project_changed": return "providerAccounts.gemini.changed";
    case "gemini_project_denied": return "providerAccounts.gemini.projectDenied";
    case "gemini_model_unavailable": return "providerAccounts.gemini.modelMissing";
    case "gemini_identity_conflict": return "providerAccounts.gemini.conflict";
    case "gemini_owner_mismatch": return "providerAccounts.gemini.owner";
    case "gemini_api_not_approved":
    case "gemini_approval_unavailable": return "providerAccounts.gemini.approval";
    case "gemini_catalog_unavailable": return "providerAccounts.gemini.catalog";
    case "gemini_grant_rejected": return "providerAccounts.gemini.grantRejected";
    case "gemini_quota_exhausted": return "providerAccounts.gemini.quota";
    case "gemini_rate_limited": return "providerAccounts.gemini.throttled";
    case "model_source_unreachable": return "providerAccounts.gemini.connection";
    case "model_source_timeout":
    case "gemini_owner_timeout": return "providerAccounts.gemini.timeout";
    case "gemini_owner_key_invalid":
    case "gemini_owner_identity_invalid":
    case "gemini_owner_verification_failed": return "providerAccounts.gemini.verification";
    case "gemini_owner_exchange_failed":
    case "gemini_owner_grant_invalid": return "providerAccounts.gemini.exchange";
    default:
      if (stage === "refresh") return "providerAccounts.geminiRefresh.unknown";
      if (stage === "projects") return "providerAccounts.gemini.unavailable";
      if (stage === "start") return "providerAccounts.gemini.startFailed";
      return "providerAccounts.gemini.failed";
  }
}
