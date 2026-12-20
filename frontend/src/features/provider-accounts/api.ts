import { del, get, post } from "@/lib/api-client";

import {
  CopilotDevicePollRequestSchema,
  CopilotDeviceStartRequestSchema,
  CopilotDeviceStartResponseSchema,
  CopilotDeviceStatusResponseSchema,
  CursorAccountOnboardRequestSchema,
  CursorAccountOnboardResponseSchema,
  GrokDevicePollRequestSchema,
  GrokDeviceStartResponseSchema,
  GrokDeviceStatusResponseSchema,
  ProviderAccountActivationResponseSchema,
  ProviderAccountDeleteResponseSchema,
  ProviderAccountOnboardRequestSchema,
  ProviderAccountOnboardResponseSchema,
  ProviderAccountPromoCompleteRequestSchema,
  ProviderAccountPromoResponseSchema,
  ProviderAccountsResponseSchema,
  ProviderActivationsResponseSchema,
  ProviderAccountStateRequestSchema,
  ProviderAccountStateResponseSchema,
} from "@/features/provider-accounts/schemas";
import type {
  CursorAccountOnboardRequest,
  ProviderAccountOnboardRequest,
  ProviderAccountPromoCompleteRequest,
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

/** Exchanges the operator's Cursor user API key once through the dedicated onboarding route. */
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

const COPILOT_DEVICE_AUTH_BASE_PATH = `${PROVIDER_ACCOUNTS_BASE_PATH}/copilot/auth`;

/** Opens one GitHub device authorization under the operator's account key. */
export function startCopilotDeviceAuth(accountKey: string) {
  return post(`${COPILOT_DEVICE_AUTH_BASE_PATH}/start`, CopilotDeviceStartResponseSchema, {
    body: CopilotDeviceStartRequestSchema.parse({ accountKey }),
  });
}

/** Runs one bounded GitHub token poll for a started Copilot device flow. */
export function pollCopilotDeviceAuth(flowId: string) {
  return post(`${COPILOT_DEVICE_AUTH_BASE_PATH}/poll`, CopilotDeviceStatusResponseSchema, {
    body: CopilotDevicePollRequestSchema.parse({ flowId }),
  });
}

const ANTIGRAVITY_BASE_PATH = `${PROVIDER_ACCOUNTS_BASE_PATH}/antigravity`;

/** Runs the proof-gated account activation for one Antigravity account key. */
export function activateAntigravityAccount(accountKey: string) {
  return post(
    `${ANTIGRAVITY_BASE_PATH}/activation/${encodeURIComponent(accountKey)}`,
    ProviderAccountActivationResponseSchema,
  );
}

/**
 * Starts the operator-assisted promo flow: moves the promo record to pending
 * and returns the official plans URL as the only external reference.
 */
export function startAntigravityPromo(accountKey: string) {
  return post(
    `${ANTIGRAVITY_BASE_PATH}/promo/${encodeURIComponent(accountKey)}/start`,
    ProviderAccountPromoResponseSchema,
  );
}

/** Completes the promo with the operator's explicit confirmation. */
export function completeAntigravityPromo(
  accountKey: string,
  payload: ProviderAccountPromoCompleteRequest,
) {
  return post(
    `${ANTIGRAVITY_BASE_PATH}/promo/${encodeURIComponent(accountKey)}/complete`,
    ProviderAccountPromoResponseSchema,
    {
      body: ProviderAccountPromoCompleteRequestSchema.parse(payload),
    },
  );
}
