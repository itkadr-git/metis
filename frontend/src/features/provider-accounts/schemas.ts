import { z } from "zod";

export const PROVIDER_ACCOUNT_STATES = [
  "active",
  "paused",
  "reauth_required",
  "banned",
  "retired",
] as const;

export type ProviderAccountState = (typeof PROVIDER_ACCOUNT_STATES)[number];

export const PROVIDER_ACCOUNT_PROVIDERS = [
  { value: "grok", labelKey: "providerAccounts.providers.grok" },
  { value: "gemini", labelKey: "providerAccounts.providers.gemini" },
  { value: "antigravity", labelKey: "providerAccounts.providers.antigravity" },
  { value: "cursor", labelKey: "providerAccounts.providers.cursor" },
  { value: "github_copilot", labelKey: "providerAccounts.providers.githubCopilot" },
] as const;

/** The provider value that routes the add form to the Cursor onboarding flow. */
export const CURSOR_PROVIDER_KEY = "cursor";

/** The provider value that routes the add form to the Copilot device-flow branch. */
export const COPILOT_PROVIDER_KEY = "github_copilot";

export const ProviderAccountSchema = z.object({
  provider: z.string(),
  accountKey: z.string(),
  state: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()),
  email: z.string().nullable().optional(),
  displayName: z.string().nullable().optional(),
  identitySubject: z.string().nullable().optional(),
  lastRefresh: z.iso.datetime({ offset: true }).nullable().optional(),
  createdAt: z.iso.datetime({ offset: true }).nullable().optional(),
  updatedAt: z.iso.datetime({ offset: true }).nullable().optional(),
});
export type ProviderAccount = z.infer<typeof ProviderAccountSchema>;

export const ProviderAccountsResponseSchema = z.object({
  accounts: z.array(ProviderAccountSchema),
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

/**
 * Safe plan-usage facts of one Cursor account, mirroring the backend view:
 * amounts in cents and usage percents only -- upstream text has no field.
 */
export const CursorPlanUsageViewSchema = z.object({
  totalSpendCents: z.number().nullable().optional(),
  includedSpendCents: z.number().nullable().optional(),
  bonusSpendCents: z.number().nullable().optional(),
  remainingCents: z.number().nullable().optional(),
  limitCents: z.number().nullable().optional(),
  autoPercentUsed: z.number().nullable().optional(),
  apiPercentUsed: z.number().nullable().optional(),
  totalPercentUsed: z.number().nullable().optional(),
});
export type CursorPlanUsageView = z.infer<typeof CursorPlanUsageViewSchema>;

/** Safe spend-limit facts of one Cursor account (amounts in cents). */
export const CursorSpendLimitUsageViewSchema = z.object({
  totalSpendCents: z.number().nullable().optional(),
  pooledLimitCents: z.number().nullable().optional(),
  pooledUsedCents: z.number().nullable().optional(),
  pooledRemainingCents: z.number().nullable().optional(),
  individualLimitCents: z.number().nullable().optional(),
  individualUsedCents: z.number().nullable().optional(),
  individualRemainingCents: z.number().nullable().optional(),
});
export type CursorSpendLimitUsageView = z.infer<typeof CursorSpendLimitUsageViewSchema>;

/**
 * Safe usage proof carried by a Cursor onboarding response: cycle bounds in
 * unix milliseconds, the numeric blocks above, and the enabled flag.
 */
export const CursorAccountUsageViewSchema = z.object({
  billingCycleStartMs: z.number().nullable().optional(),
  billingCycleEndMs: z.number().nullable().optional(),
  enabled: z.boolean().nullable().optional(),
  planUsage: CursorPlanUsageViewSchema,
  spendLimitUsage: CursorSpendLimitUsageViewSchema.nullable().optional(),
});
export type CursorAccountUsageView = z.infer<typeof CursorAccountUsageViewSchema>;

/**
 * The operator's Cursor onboarding request: the user API key exists only to be
 * exchanged once server-side and is never kept past a successful submit.
 */
export const CursorAccountOnboardRequestSchema = z.object({
  accountKey: z.string().min(1).max(512),
  apiKey: z.string().min(1),
});
export type CursorAccountOnboardRequest = z.infer<typeof CursorAccountOnboardRequestSchema>;

/**
 * Outcome of one Cursor onboarding: the stored view, lifecycle facts and the
 * safe usage proof. No credential field and no raw upstream payload field.
 */
export const CursorAccountOnboardResponseSchema = z.object({
  account: ProviderAccountSchema,
  created: z.boolean(),
  previousState: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()).nullable().optional(),
  usage: CursorAccountUsageViewSchema,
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

/**
 * Independent activation axis: one record per (provider, account, program).
 * Activation states never feed back into the lifecycle state above.
 */
export const PROVIDER_ACTIVATION_STATES = [
  "not_activated",
  "pending",
  "activated",
  "failed",
  "revoked",
] as const;
export type ProviderActivationState = (typeof PROVIDER_ACTIVATION_STATES)[number];

/** Programs the backend tracks per account; Antigravity-only today. */
export const PROVIDER_ACTIVATION_PROGRAMS = [
  "antigravity_account_activation",
  "antigravity_promo",
] as const;
export type ProviderActivationProgram = (typeof PROVIDER_ACTIVATION_PROGRAMS)[number];

export const ProviderActivationSchema = z.object({
  provider: z.string(),
  accountKey: z.string(),
  program: z.enum(PROVIDER_ACTIVATION_PROGRAMS).or(z.string()),
  state: z.enum(PROVIDER_ACTIVATION_STATES).or(z.string()),
  createdAt: z.iso.datetime({ offset: true }).nullable().optional(),
  updatedAt: z.iso.datetime({ offset: true }).nullable().optional(),
});
export type ProviderActivation = z.infer<typeof ProviderActivationSchema>;

export const ProviderActivationsResponseSchema = z.object({
  activations: z.array(ProviderActivationSchema),
});
export type ProviderActivationsResponse = z.infer<typeof ProviderActivationsResponseSchema>;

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
});
export type GrokDeviceStatusResponse = z.infer<typeof GrokDeviceStatusResponseSchema>;

export type CopilotDeviceFlowStatus = GrokDeviceFlowStatus;

/** The operator's Copilot device-onboarding start: the stable account key only. */
export const CopilotDeviceStartRequestSchema = z.object({
  accountKey: z.string().min(1).max(512),
});
export type CopilotDeviceStartRequest = z.infer<typeof CopilotDeviceStartRequestSchema>;

/** The RFC 8628 offer of one started Copilot device flow. No device code crosses the wire. */
export const CopilotDeviceStartResponseSchema = z.object({
  flowId: z.string().min(1).max(128),
  verificationUrl: z.string().url(),
  userCode: z.string().min(1),
  intervalSeconds: z.number().int().positive(),
  expiresInSeconds: z.number().int().positive(),
});
export type CopilotDeviceStartResponse = z.infer<typeof CopilotDeviceStartResponseSchema>;

export const CopilotDevicePollRequestSchema = z.object({
  flowId: z.string().min(1).max(128),
});

/**
 * Outcome of one Copilot device-flow poll: the shared device-flow shape plus
 * the session's safe metadata on success -- the expiry instant and the
 * refresh hint. The durable token, the device code, the session token and
 * any upstream text have no field here.
 */
export const CopilotDeviceStatusResponseSchema = z.object({
  status: z.enum(GROK_DEVICE_FLOW_STATUSES),
  errorMessage: z.string().nullable().optional(),
  intervalSeconds: z.number().int().positive().nullable().optional(),
  expiresInSeconds: z.number().int().nonnegative().nullable().optional(),
  account: ProviderAccountSchema.nullable().optional(),
  created: z.boolean().nullable().optional(),
  previousState: z.enum(PROVIDER_ACCOUNT_STATES).or(z.string()).nullable().optional(),
  sessionExpiresAt: z.iso.datetime({ offset: true }).nullable().optional(),
  sessionRefreshInSeconds: z.number().int().nonnegative().nullable().optional(),
});
export type CopilotDeviceStatusResponse = z.infer<typeof CopilotDeviceStatusResponseSchema>;

/**
 * Typed outcomes of one Antigravity account-activation request, mirroring the
 * backend enum. `activated`/`already_activated` are the only successes; every
 * other outcome is a pending or refusal fact the UI must never show as success.
 */
export const ANTIGRAVITY_ACTIVATION_OUTCOMES = [
  "activated",
  "already_activated",
  "account_missing",
  "eligibility_refused",
  "catalog_refused",
  "probe_failed",
  "pending",
  "onboard_refused",
  "reimport_superseded",
  "activation_graph_refused",
] as const;
export type AntigravityActivationOutcome = (typeof ANTIGRAVITY_ACTIVATION_OUTCOMES)[number];

/** Typed outcomes of one Antigravity promo start/complete step. */
export const ANTIGRAVITY_PROMO_OUTCOMES = [
  "pending",
  "activated",
  "already_activated",
  "account_missing",
  "promo_not_started",
  "confirmation_refused",
  "entitlement_pending",
  "probe_failed",
  "activation_graph_refused",
] as const;
export type AntigravityPromoOutcome = (typeof ANTIGRAVITY_PROMO_OUTCOMES)[number];

/** Single source of truth for "this outcome may render as success". */
const ANTIGRAVITY_SUCCESS_OUTCOMES: readonly string[] = ["activated", "already_activated"];

export function isAntigravityActivationSuccess(outcome: string): boolean {
  return ANTIGRAVITY_SUCCESS_OUTCOMES.includes(outcome);
}

export function isAntigravityPromoSuccess(outcome: string): boolean {
  return ANTIGRAVITY_SUCCESS_OUTCOMES.includes(outcome);
}

/**
 * Operator-facing result of one Antigravity account-activation call: outcome
 * facts only -- no project id, tier, verdict, credential or raw upstream field.
 */
export const ProviderAccountActivationResponseSchema = z.object({
  outcome: z.enum(ANTIGRAVITY_ACTIVATION_OUTCOMES).or(z.string()),
  changed: z.boolean(),
  denialReason: z.string().nullish(),
  catalogModelCount: z.number().int().nonnegative(),
});
export type ProviderAccountActivationResponse = z.infer<
  typeof ProviderAccountActivationResponseSchema
>;

/**
 * Operator-facing result of one promo start/complete step: outcome facts and
 * safe external references only. `plansUrl` is set by a pending start and is
 * always the official plans URL the backend issued.
 */
export const ProviderAccountPromoResponseSchema = z.object({
  outcome: z.enum(ANTIGRAVITY_PROMO_OUTCOMES).or(z.string()),
  changed: z.boolean(),
  plansUrl: z.string().url().nullish(),
  campaignReference: z.string().nullish(),
  denialReason: z.string().nullish(),
  catalogModelCount: z.number().int().nonnegative(),
});
export type ProviderAccountPromoResponse = z.infer<typeof ProviderAccountPromoResponseSchema>;

/**
 * The operator's typed promo confirmation: an explicit `confirmed: true` plus
 * an optional bounded campaign reference. The operator identity itself never
 * travels here -- the backend derives it from the dashboard principal.
 */
export const ProviderAccountPromoCompleteRequestSchema = z.object({
  confirmed: z.literal(true),
  campaignReference: z.string().max(256).nullish(),
});
export type ProviderAccountPromoCompleteRequest = z.infer<
  typeof ProviderAccountPromoCompleteRequestSchema
>;
