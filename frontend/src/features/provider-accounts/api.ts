import { del, get, post } from "@/lib/api-client";

import {
  CursorAccountOnboardRequestSchema,
  CursorAccountOnboardResponseSchema,
  type CursorAccountOnboardRequest,
  GrokCatalogApplyRequestSchema,
  GrokCatalogPreviewRequestSchema,
  GrokCatalogPreviewSchema,
  type GrokCatalogApplyRequest,
  GrokDevicePollRequestSchema,
  GrokDeviceStartResponseSchema,
  GrokDeviceStatusResponseSchema,
  GrokProbeRequestSchema,
  GrokProbeResponseSchema,
  GrokSourceSetupSchema,
  ProviderAccountDeleteResponseSchema,
  ProviderAccountOnboardRequestSchema,
  ProviderAccountOnboardResponseSchema,
  ProviderAccountsResponseSchema,
  ProviderAccountStateRequestSchema,
  ProviderAccountStateResponseSchema,
} from "@/features/provider-accounts/schemas";
import type {
  GrokProbeRequest,
  ProviderAccountOnboardRequest,
  ProviderAccountState,
} from "@/features/provider-accounts/schemas";

const PROVIDER_ACCOUNTS_BASE_PATH = "/api/provider-accounts";

export function listProviderAccounts(provider?: string) {
  const suffix = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  return get(`${PROVIDER_ACCOUNTS_BASE_PATH}${suffix}`, ProviderAccountsResponseSchema);
}

export function onboardProviderAccount(payload: ProviderAccountOnboardRequest) {
  return post(`${PROVIDER_ACCOUNTS_BASE_PATH}/onboard`, ProviderAccountOnboardResponseSchema, {
    body: ProviderAccountOnboardRequestSchema.parse(payload),
  });
}

export function onboardCursorAccount(payload: CursorAccountOnboardRequest) {
  return post(`${PROVIDER_ACCOUNTS_BASE_PATH}/cursor/onboard`, CursorAccountOnboardResponseSchema, {
    body: CursorAccountOnboardRequestSchema.parse(payload),
  });
}

export function deleteProviderAccount(provider: string, accountKey: string) {
  return del(
    `${PROVIDER_ACCOUNTS_BASE_PATH}/${encodeURIComponent(provider)}/${encodeURIComponent(accountKey)}`,
    ProviderAccountDeleteResponseSchema,
  );
}

export function setProviderAccountState(
  provider: string,
  accountKey: string,
  state: ProviderAccountState,
) {
  return post(
    `${PROVIDER_ACCOUNTS_BASE_PATH}/${encodeURIComponent(provider)}/${encodeURIComponent(accountKey)}/state`,
    ProviderAccountStateResponseSchema,
    {
      body: ProviderAccountStateRequestSchema.parse({ state }),
    },
  );
}

const GROK_DEVICE_AUTH_BASE_PATH = `${PROVIDER_ACCOUNTS_BASE_PATH}/grok/auth`;

export function startGrokDeviceAuth() {
  return post(GROK_DEVICE_AUTH_BASE_PATH + "/start", GrokDeviceStartResponseSchema);
}

export function pollGrokDeviceAuth(flowId: string) {
  return post(`${GROK_DEVICE_AUTH_BASE_PATH}/poll`, GrokDeviceStatusResponseSchema, {
    body: GrokDevicePollRequestSchema.parse({ flowId }),
  });
}

export async function previewGrokCatalog(accountKey: string, sourceId: string | undefined, signal: AbortSignal) {
  const plan = await post(`${GROK_DEVICE_AUTH_BASE_PATH}/sync/preview`, GrokCatalogPreviewSchema, {
    body: GrokCatalogPreviewRequestSchema.parse({ accountKey, sourceId }),
    signal,
    timeoutMs: 30_000,
  });
  if (sourceId && plan.status === "ready" && plan.sourceId !== sourceId) throw new Error("grok_source_changed");
  return plan;
}

export async function applyGrokCatalog(payload: GrokCatalogApplyRequest) {
  const setup = await post(`${GROK_DEVICE_AUTH_BASE_PATH}/sync/apply`, GrokSourceSetupSchema, {
    body: GrokCatalogApplyRequestSchema.parse(payload),
    timeoutMs: 30_000,
  });
  if (setup.sourceId !== payload.sourceId || !["configured", "review_required"].includes(setup.status)) {
    throw new Error("grok_apply_unverified");
  }
  return setup;
}

export function runGrokProbe(payload: GrokProbeRequest) {
  return post(`${PROVIDER_ACCOUNTS_BASE_PATH}/grok/probe`, GrokProbeResponseSchema, {
    body: GrokProbeRequestSchema.parse(payload),
    timeoutMs: 120_000,
  });
}
