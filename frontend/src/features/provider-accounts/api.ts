import { del, get, post } from "@/lib/api-client";

import {
  GrokDevicePollRequestSchema,
  GrokDeviceStartResponseSchema,
  GrokDeviceStatusResponseSchema,
  ProviderAccountDeleteResponseSchema,
  ProviderAccountOnboardRequestSchema,
  ProviderAccountOnboardResponseSchema,
  ProviderAccountsResponseSchema,
  ProviderActivationsResponseSchema,
  ProviderAccountStateRequestSchema,
  ProviderAccountStateResponseSchema,
} from "@/features/provider-accounts/schemas";
import type {
  ProviderAccountOnboardRequest,
  ProviderAccountState,
} from "@/features/provider-accounts/schemas";

const PROVIDER_ACCOUNTS_BASE_PATH = "/api/provider-accounts";

export function listProviderAccounts(provider?: string) {
  const suffix = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  return get(`${PROVIDER_ACCOUNTS_BASE_PATH}${suffix}`, ProviderAccountsResponseSchema);
}

export function listProviderActivations() {
  return get(`${PROVIDER_ACCOUNTS_BASE_PATH}/activations`, ProviderActivationsResponseSchema);
}

export function onboardProviderAccount(payload: ProviderAccountOnboardRequest) {
  return post(`${PROVIDER_ACCOUNTS_BASE_PATH}/onboard`, ProviderAccountOnboardResponseSchema, {
    body: ProviderAccountOnboardRequestSchema.parse(payload),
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
