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
const projects = z.strictObject({ projects: z.array(project).max(32) });
const start = z.strictObject({
  flowId: reference,
  authorizationUrl: z.string().max(4096).refine(isGoogleApproval),
  expiresInSeconds: z.literal(600),
});
const poll = z.discriminatedUnion("status", [
  z.strictObject({ status: z.literal("pending") }),
  z.strictObject({ status: z.literal("success"), model }),
]);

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

export async function geminiProjects(signal: AbortSignal) {
  const payload = await get(`${base}/projects`, z.unknown(), { ...options, signal });
  const parsed = projects.safeParse(payload);
  if (!parsed.success) throw new Error("Invalid project list");
  const items = parsed.data.projects;
  if (new Set(items.map((p) => p.ref)).size !== items.length ||
      new Set(items.map((p) => p.label.toLowerCase())).size !== items.length) throw new Error("Ambiguous projects");
  return items;
}

export function cancelGemini(flowId: string) {
  void post(`${base}/cancel`, z.unknown(), { ...options, body: { flowId } }).catch(() => undefined);
}

export async function startGemini(projectRef: string, selectedModel: string) {
  const payload = await post(`${base}/start`, z.unknown(), {
    ...options, body: { projectRef, model: selectedModel, confirmed: true },
  });
  const parsed = start.safeParse(payload);
  if (parsed.success) return parsed.data;
  const claim = z.object({ flowId: reference }).safeParse(payload);
  if (claim.success) cancelGemini(claim.data.flowId);
  throw new Error("Invalid Gemini handoff");
}

export async function pollGemini(flowId: string, selectedModel: string, signal: AbortSignal) {
  const result = poll.safeParse(await post(`${base}/poll`, z.unknown(), {
    ...options, signal, timeoutMs: 110_000, body: { flowId },
  }));
  if (!result.success || (result.data.status === "success" && result.data.model !== selectedModel)) {
    throw new Error("Invalid Gemini result");
  }
  return result.data.status;
}

export function geminiError(error: unknown, stage: "projects" | "start" | "poll") {
  switch (error instanceof ApiError ? error.code : null) {
    case "gemini_session_changed":
    case "admin_access_required":
    case "permission_denied":
    case "read_only_access": return "providerAccounts.gemini.session";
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
      if (stage === "projects") return "providerAccounts.gemini.unavailable";
      if (stage === "start") return "providerAccounts.gemini.startFailed";
      return "providerAccounts.gemini.failed";
  }
}
