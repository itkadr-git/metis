import { z } from "zod";

import { get } from "@/lib/api-client";

export const WEB_SESSION_STATES = ["idle", "busy", "missing", "expired", "unconfirmed", "closing", "cleanup_failed"] as const;
export type WebSessionState = (typeof WEB_SESSION_STATES)[number];

const webProfile = z.strictObject({
  number: z.int().positive().max(2147483647),
  email: z.string().max(320).regex(/^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/),
  importedAt: z.iso.datetime({ offset: true }),
  status: z.enum(["unverified", ...WEB_SESSION_STATES]),
});

const inventory = z.strictObject({
  sessionsEnabled: z.boolean().optional(),
  profiles: z.array(webProfile).max(1000).refine((rows) =>
    rows.every((row, i) => i === 0 || row.number > rows[i - 1]!.number) &&
    new Set(rows.map((row) => row.email)).size === rows.length),
}).refine(({ profiles, sessionsEnabled }) =>
  profiles.every((row) => (row.status !== "unverified") === (sessionsEnabled === true)));

export type GeminiWebProfile = z.infer<typeof webProfile>;

export async function listGeminiWebProfiles(signal: AbortSignal) {
  const response = await get("/api/provider-accounts/gemini-web-profiles?includeSessions=true", z.unknown(), {
    signal, cache: "no-store", timeoutMs: 15_000, skipStepUp: true,
  });
  const result = inventory.safeParse(response);
  if (!result.success) throw new Error("Invalid web profile inventory");
  return result.data;
}
