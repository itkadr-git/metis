import { z } from "zod";

export const PROVIDER_ACCOUNT_STATES = [
  "active",
  "paused",
  "reauth_required",
  "banned",
  "retired",
] as const;

export type ProviderAccountState = (typeof PROVIDER_ACCOUNT_STATES)[number];

export const GROK_PROVIDER_KEY = "grok";
export const CURSOR_PROVIDER_KEY = "cursor";

export const PROVIDER_ACCOUNT_PROVIDERS = [
  { value: GROK_PROVIDER_KEY, labelKey: "providerAccounts.providers.grok" },
  { value: "gemini", labelKey: "providerAccounts.providers.gemini" },
  { value: "antigravity", labelKey: "providerAccounts.providers.antigravity" },
  { value: CURSOR_PROVIDER_KEY, labelKey: "providerAccounts.providers.cursor" },
  { value: "github_copilot", labelKey: "providerAccounts.providers.githubCopilot" },
] as const;

export const GrokQuotaObservationSchema = z.object({
  plan: z.string().nullable(),
  previousPlan: z.string().nullish(),
  usagePercent: z.number().nullable(),
  usedPercent: z.number().nullable(),
  periodEnd: z.string().nullable(),
  billingPeriodEnd: z.string().nullable(),
  partial: z.boolean(),
  failedWindows: z.array(z.string()),
  observedAt: z.iso.datetime({ offset: true }),
  weeklyObservedAt: z.iso.datetime({ offset: true }).nullish(),
  monthlyObservedAt: z.iso.datetime({ offset: true }).nullish(),
  historical: z.boolean().optional(),
});
export type GrokQuotaObservation = z.infer<typeof GrokQuotaObservationSchema>;

export const GrokBillingObservationSchema = GrokQuotaObservationSchema.extend({
  monthlyLimitCents: z.number().nullable(),
  usedCents: z.number().nullable(),
  periodStart: z.string().nullable(),
  billingPeriodStart: z.string().nullable(),
  prepaidBalance: z.number().nullable(),
  onDemandCap: z.number().nullable(),
  onDemandUsed: z.number().nullable(),
});

export const GrokSourceSetupSchema = z.object({
  status: z.enum([
    "not_synced",
    "syncing",
    "configured",
    "catalog_unavailable",
    "account_inactive",
    "reauth_required",
    "source_disabled",
    "review_required",
    "setup_failed",
    "superseded",
  ]),
  sourceId: z.string().nullable(),
  models: z.array(z.string()),
  lastSuccessAt: z.iso.datetime({ offset: true }).nullable(),
  billing: GrokBillingObservationSchema.nullish(),
  accessRecovery: z.enum(["renewing", "retry", "rejected", "unconfirmed", "exhausted"]).optional(),
  retryNotBefore: z.iso.datetime({ offset: true }).optional(),
});
export type GrokSourceSetup = z.infer<typeof GrokSourceSetupSchema>;

const CursorSourceSetupSchema = GrokSourceSetupSchema.omit({ billing: true, accessRecovery: true, retryNotBefore: true }).extend({
  status: z.enum([
    "configured", "account_inactive", "reauth_required", "source_disabled", "not_synced", "review_required",
  ]),
});

const GrokSourceIdSchema = z.string().min(1).max(255).regex(/\S/);
const GrokRevisionSchema = z.string().regex(/^[a-f0-9]{64}$/);

export const GrokCatalogPreviewRequestSchema = z.object({
  accountKey: z.string().min(1).max(512).regex(/\S/),
  sourceId: GrokSourceIdSchema.optional(),
});

export const GrokCatalogApplyRequestSchema = GrokCatalogPreviewRequestSchema.extend({
  sourceId: GrokSourceIdSchema,
  revision: GrokRevisionSchema,
});
export type GrokCatalogApplyRequest = z.infer<typeof GrokCatalogApplyRequestSchema>;

const GrokPreviewBaseSchema = z.object({
  currentSourceId: GrokSourceIdSchema.nullable(),
  candidates: z.array(z.object({
    id: GrokSourceIdSchema,
    name: z.string().min(1),
    isEnabled: z.boolean(),
    compatible: z.boolean(),
  })),
  addedModels: z.array(z.string()),
  retainedModels: z.array(z.string()),
  disabledModels: z.array(z.string()),
  unconfirmedModels: z.array(z.string()),
  conflicts: z.array(z.string()),
});

export const GrokCatalogPreviewSchema = z.discriminatedUnion("status", [
  GrokPreviewBaseSchema.extend({
    status: z.literal("ready"),
    action: z.enum(["create", "reuse", "adopt"]),
    revision: GrokRevisionSchema,
    sourceId: GrokSourceIdSchema,
  }),
  GrokPreviewBaseSchema.extend({
    status: z.enum([
      "choose_source", "source_missing", "source_disabled", "source_invalid", "model_conflict",
      "account_inactive", "reauth_required", "catalog_unavailable", "syncing", "superseded", "setup_failed",
    ]),
    action: z.null(),
    revision: z.null(),
    sourceId: GrokSourceIdSchema.nullable(),
  }),
]).refine((plan) => {
  if (plan.status !== "ready") return true;
  if (plan.conflicts.length) return false;
  if (plan.action === "create") return !plan.candidates.length && !plan.currentSourceId;
  const selected = plan.candidates.filter((candidate) => candidate.id === plan.sourceId);
  return selected.length === 1 && selected[0].isEnabled && selected[0].compatible
    && (plan.action === "reuse") === (plan.sourceId === plan.currentSourceId);
});
export type GrokCatalogPreview = z.infer<typeof GrokCatalogPreviewSchema>;

export const ProviderAccountRefSchema = z.string().length(32).regex(/^[0-9a-f]+$/);

function needsGeminiSignIn(status: string) {
  return status === "reauth_required" || status === "grant_rejected";
}

const GeminiSetupSchema = z.strictObject({
  label: z.string().regex(/^[\p{L}\p{N}_ .()-]{1,64}$/u).refine((text) => text.trim() === text && text.length > 0),
  billing: z.enum(["free_tier", "paid_api"]),
  status: z.enum([
    "configured", "not_configured", "account_inactive", "reauth_required", "source_disabled", "not_synced", "review_required",
    "grant_rejected", "project_denied",
  ]),
  canReconnect: z.literal(true).optional(),
  refreshRef: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  models: z.array(z.string().regex(/^gemini\/[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,126}[A-Za-z0-9])?$/)
    .refine((name) => !name.includes(".."))).max(100),
}).refine(({ status, models, canReconnect, refreshRef }) => (canReconnect === undefined || needsGeminiSignIn(status)) &&
  (!refreshRef || (!needsGeminiSignIn(status) && status !== "account_inactive")) &&
  (status === "configured") === (models.length > 0) && new Set(models).size === models.length);

const refreshTimestamp = z.iso.datetime({ offset: true });

export const ProviderAccountSchema = z.object({
  provider: z.string(),
  accountKey: z.string(),
  providerAccountRef: ProviderAccountRefSchema.optional(),
  state: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()),
  email: z.string().nullable().optional(),
  displayName: z.string().nullable().optional(),
  identitySubject: z.string().nullable().optional(),
  lastRefresh: refreshTimestamp.nullable().optional(),
  createdAt: z.iso.datetime({ offset: true }).nullable().optional(),
  updatedAt: z.iso.datetime({ offset: true }).nullable().optional(),
  sourceSetup: GrokSourceSetupSchema.nullish(),
  geminiSetup: GeminiSetupSchema.optional().catch(undefined),
});
export type ProviderAccount = z.infer<typeof ProviderAccountSchema>;

export function grokProgress(account: ProviderAccount) {
  const setup = account.sourceSetup;
  if (account.provider !== GROK_PROVIDER_KEY || account.state !== "active" || setup?.status !== "syncing") return;
  if (setup.accessRecovery === "renewing" || setup.accessRecovery === "retry") return setup.accessRecovery;
}

export function visibleGeminiSetup(account: ProviderAccount, authorized: boolean) {
  if (!authorized || account.provider !== "gemini" || !/^gemini-api-[a-f0-9]{32}$/.test(account.accountKey)) return;
  if (account.geminiSetup?.status === "configured" && account.state !== "active") return;
  return account.geminiSetup;
}

export function geminiRenewalTarget(account: ProviderAccount, setup: NonNullable<ProviderAccount["geminiSetup"]>) {
  const { accountKey, lastRefresh, state } = account;
  if (location.protocol !== "https:" || !needsGeminiSignIn(setup.status) || setup.canReconnect !== true ||
      (state !== "active" && state !== "reauth_required") || !lastRefresh || !refreshTimestamp.safeParse(lastRefresh).success) return;
  return { accountKey, lastRefresh, label: setup.label, billing: setup.billing };
}

const CursorProviderAccountSchema = ProviderAccountSchema.extend({
  provider: z.literal(CURSOR_PROVIDER_KEY),
  sourceSetup: CursorSourceSetupSchema.nullish(),
});

export const ProviderAccountsResponseSchema = z.object({
  geminiOnboarding: z.literal(true).optional().catch(undefined),
  accounts: z.array(z.union([
    CursorProviderAccountSchema,
    ProviderAccountSchema.extend({ provider: z.string().refine((provider) => provider !== CURSOR_PROVIDER_KEY) }),
  ])),
});

export const ProviderAccountOnboardRequestSchema = z.object({
  provider: z.string().min(1).max(64),
  accountKey: z.string().min(1).max(512),
  accessToken: z.string().min(1),
  refreshToken: z.string().min(1),
  idToken: z.string().min(1).nullish(),
  email: z.string().max(320).nullish(),
  displayName: z.string().max(256).nullish(),
  identitySubject: z.string().max(512).nullish(),
});
export type ProviderAccountOnboardRequest = z.infer<typeof ProviderAccountOnboardRequestSchema>;

export const ProviderAccountOnboardResponseSchema = z.object({
  account: ProviderAccountSchema,
  created: z.boolean(),
  previousState: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()).nullable().optional(),
});

export const CursorAccountOnboardRequestSchema = z.object({
  apiKey: z.string().max(64 * 1024).regex(/\S/),
});
export type CursorAccountOnboardRequest = z.infer<typeof CursorAccountOnboardRequestSchema>;

const cursorAmount = z.int().nullable();
const CursorUsageSchema = z.object({
  billingCycleStartMs: z.int().min(-8.64e15).max(8.64e15).nullable(),
  billingCycleEndMs: z.int().min(-8.64e15).max(8.64e15).nullable(),
  enabled: z.boolean().nullable(),
  planUsage: z.object({
    totalSpend: cursorAmount,
    includedSpend: cursorAmount,
    bonusSpend: cursorAmount,
    remaining: cursorAmount,
    limit: cursorAmount,
    remainingBonus: z.boolean().nullable(),
    autoPercentUsed: z.number().nullable(),
    apiPercentUsed: z.number().nullable(),
    totalPercentUsed: z.number().nullable(),
  }),
  spendLimitUsage: z.object({
    totalSpend: cursorAmount,
    pooledLimit: cursorAmount,
    pooledUsed: cursorAmount,
    pooledRemaining: cursorAmount,
    individualLimit: cursorAmount,
    individualUsed: cursorAmount,
    individualRemaining: cursorAmount,
  }).nullable(),
});

export const CursorAccountOnboardResponseSchema = ProviderAccountOnboardResponseSchema.extend({
  account: CursorProviderAccountSchema,
  usage: CursorUsageSchema,
});
export type CursorAccountOnboardResponse = z.infer<typeof CursorAccountOnboardResponseSchema>;

export const ProviderAccountDeleteResponseSchema = z.object({
  provider: z.string(),
  accountKey: z.string(),
  status: z.enum(["deleted", "absent"]),
  removed: z.boolean(),
});

export const ProviderAccountStateRequestSchema = z.object({
  state: z.enum(PROVIDER_ACCOUNT_STATES),
});
export type ProviderAccountStateRequest = z.infer<typeof ProviderAccountStateRequestSchema>;

export const ProviderAccountStateResponseSchema = z.object({
  account: ProviderAccountSchema,
  previousState: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()),
  changed: z.boolean(),
});
export type ProviderAccountStateResponse = z.infer<typeof ProviderAccountStateResponseSchema>;

export const GROK_DEVICE_FLOW_STATUSES = [
  "pending",
  "success",
  "expired",
  "denied",
  "error",
] as const;
export type GrokDeviceFlowStatus = (typeof GROK_DEVICE_FLOW_STATUSES)[number];

/** The operator-facing offer of one started Grok device flow. No device code crosses the wire. */
export const GrokDeviceStartResponseSchema = z.object({
  flowId: z.string().min(1).max(128),
  verificationUrl: z.string().url(),
  userCode: z.string().min(1),
  intervalSeconds: z.number().int().positive(),
  expiresInSeconds: z.number().int().positive(),
});
export type GrokDeviceStartResponse = z.infer<typeof GrokDeviceStartResponseSchema>;

export const GrokDevicePollRequestSchema = z.object({
  flowId: z.string().min(1).max(128),
});

export const GrokDeviceStatusResponseSchema = z.object({
  status: z.enum(GROK_DEVICE_FLOW_STATUSES),
  errorMessage: z.string().nullable().optional(),
  intervalSeconds: z.number().int().positive().nullable().optional(),
  expiresInSeconds: z.number().int().nonnegative().nullable().optional(),
  account: ProviderAccountSchema.nullable().optional(),
  created: z.boolean().nullable().optional(),
  previousState: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()).nullable().optional(),
  sourceSetup: GrokSourceSetupSchema.nullish(),
});
export type GrokDeviceStatusResponse = z.infer<typeof GrokDeviceStatusResponseSchema>;

export const GrokProbeRequestSchema = z.object({
  accountKey: z.string().min(1).max(512).regex(/\S/),
  apiKeyId: z.string().min(1).max(255).regex(/\S/),
  model: z.string().min(1).max(512).regex(/\S/),
  confirmed: z.literal(true),
});
export type GrokProbeRequest = z.infer<typeof GrokProbeRequestSchema>;

export const GrokProbeResponseSchema = z.object({
  outcome: z.enum(["success", "incomplete", "error"]),
  probeId: z.string().min(1),
  startedAt: z.iso.datetime({ offset: true }),
  completedAt: z.iso.datetime({ offset: true }),
  publicModel: z.string().min(1),
  actualModel: z.string().min(1).nullish(),
  billing: GrokBillingObservationSchema.nullish(),
  upstreamResponseId: z.string().min(1).nullish(),
  errorCode: z.string().min(1).optional(),
});
export type GrokProbeResponse = z.infer<typeof GrokProbeResponseSchema>;
