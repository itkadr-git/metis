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

export const ProviderAccountDeleteResponseSchema = z.object({
  provider: z.string(),
  accountKey: z.string(),
  status: z.enum(["deleted", "absent"]),
  removed: z.boolean(),
});
