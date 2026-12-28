import { z } from "zod";

import { CursorAccountOnboardResponseSchema } from "@/features/provider-accounts/schemas";
import { ApiError, post } from "@/lib/api-client";

const base = "/api/provider-accounts/cursor/auth";
const startSchema = z.object({
  flowId: z.string().length(43).regex(/^[A-Za-z0-9_-]+$/),
  verificationUrl: z.unknown(),
  intervalSeconds: z.literal(2),
  expiresInSeconds: z.int().positive().max(180),
});
const pollSchema = z.discriminatedUnion("status", [
  z.object({ status: z.literal("pending") }),
  z.object({ status: z.literal("success"), result: CursorAccountOnboardResponseSchema }),
]);
const cancelSchema = z.object({ status: z.literal("cancelled") });

async function request<T>(action: "start" | "poll" | "cancel", body: object, schema: z.ZodType<T>, signal?: AbortSignal) {
  // Validate locally so response payloads never reach the API client's schema diagnostics.
  try {
    const payload = await post(`${base}/${action}`, z.unknown(), {
      body,
      cache: "no-store",
      headers: { "Cache-Control": "no-store" },
      timeoutMs: action === "poll" ? 110_000 : 15_000,
      signal,
    });
    const parsed = schema.safeParse(payload);
    if (parsed.success) return parsed.data;
  } catch (error) {
    if (error instanceof ApiError) throw new ApiError({ status: error.status, code: error.code, message: "Cursor login request failed" });
  }
  throw new ApiError({ status: 0, code: "cursor_login_failed", message: "Cursor login request failed" });
}

export const startCursorLogin = () => request("start", {}, startSchema);
export const pollCursorLogin = (flowId: string, signal: AbortSignal) => request("poll", { flowId }, pollSchema, signal);
export const cancelCursorLogin = (flowId: string) => request("cancel", { flowId }, cancelSchema);

export function cursorApprovalLink(value: unknown): string | null {
  const prefix = "https://cursor.com/loginDeepControl?";
  if (typeof value !== "string" || value.length > 1024 || !value.startsWith(prefix)) return null;
  // Reject escapes and control characters before a URL parser can normalize them.
  const query = value.slice(prefix.length);
  if (/[^A-Za-z0-9_=&-]/.test(query) || query.split("&").length !== 4) return null;
  const params = new URLSearchParams(query);
  if (params.get("mode") !== "login" || params.get("redirectTarget") !== "sdk") return null;
  if (!/^[A-Za-z0-9_-]{43}$/.test(params.get("challenge") ?? "")) return null;
  if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(params.get("uuid") ?? "")) return null;
  return value;
}
