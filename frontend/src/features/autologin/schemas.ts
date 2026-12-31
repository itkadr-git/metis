import { z } from "zod";

export const AutologinAccountSchema = z.object({
  n: z.number().int(),
  label: z.string().default(""),
  provider: z.string().default("openai"),
  emailRecoveryAccountId: z.string().min(1).nullish(),
  poolStatus: z.string().nullish(),
  stopReason: z.string().nullish(),
  state: z.string(),
  stateRu: z.string().nullable().optional(),
  error: z.string().nullable().optional(),
  email: z.string().nullable().optional(),
  auto: z.object({
    state: z.string().default("idle"),
    step: z.string().nullable().optional(),
    failures: z.number().default(0),
    halt: z.boolean().default(false),
    lastAttempt: z.number().nullable().optional(),
    window: z.boolean().default(false),
    attemptActive: z.boolean().optional(),
    error: z.string().nullable().optional(),
  }),
  queue: z.object({ pos: z.number(), total: z.number() }).nullable().optional(),
  verificationUrl: z.string().nullable().optional(),
  userCode: z.string().nullable().optional(),
  expiresAt: z.number().nullable().optional(),
  limitedUntil: z.number().nullable().optional(),
  lastOk: z.number().nullable().optional(),
});

export const AutologinAccountsResponseSchema = z.object({
  accounts: z.array(AutologinAccountSchema).default([]),
  poolReauthCount: z.number().int().nonnegative().optional(),
});

export const AutologinImportResponseSchema = z.object({
  linkedActive: z.number().default(0),
  queuedLogin: z.number().default(0),
  created: z.number().default(0),
  errors: z.array(z.object({ line: z.number(), reason: z.string() })).default([]),
  skipped: z.array(z.object({ line: z.number(), n: z.number(), result: z.string(), reason: z.string().optional() })).default([]),
  items: z.array(z.object({ line: z.number(), n: z.number(), result: z.string(), saved: z.boolean().nullable().optional() })).default([]),
  smsLinksAdded: z.number().default(0),
  queue: z.object({ length: z.number() }).partial().default({}),
});

export const AutologinScreenSchema = z.object({
  jpegB64: z.string(),
  w: z.number(),
  screenW: z.number(),
  screenH: z.number(),
  state: z.string().nullable().optional(),
  step: z.string().nullable().optional(),
  urlHost: z.string().default(""),
  ts: z.number(),
});

export const AutologinPhoneResponseSchema = z.object({
  ok: z.boolean(),
  country: z.object({ iso: z.string(), nameRu: z.string(), dial: z.string() }).nullable().optional(),
});

export const AutologinOkResponseSchema = z.object({ ok: z.boolean() });

export const AutologinSmsLinksResponseSchema = z.object({
  added: z.number(),
  found: z.number(),
});

export const AutologinSmsControlResponseSchema = z.object({
  accepted: z.boolean(),
  id: z.string(),
  n: z.number(),
  action: z.string(),
});

export const AutologinSmsSettingsSchema = z.object({
  provider: z.enum(["manual", "cdkfast", "onlinesim"]),
  onlinesimKeySet: z.boolean(),
  onlinesimCountry: z.string(),
  yescaptchaKeySet: z.boolean().default(false),
  links: z.record(z.string(), z.number()),
});

export type AutologinSmsSettings = z.infer<typeof AutologinSmsSettingsSchema>;
export type AutologinAccount = z.infer<typeof AutologinAccountSchema>;
export type AutologinImportResponse = z.infer<typeof AutologinImportResponseSchema>;
