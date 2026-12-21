import { del, get, post, put } from "@/lib/api-client";

import {
  AutologinAccountSchema,
  AutologinAccountsResponseSchema,
  AutologinImportResponseSchema,
  AutologinOkResponseSchema,
  AutologinPhoneResponseSchema,
  AutologinScreenSchema,
  AutologinSmsControlResponseSchema,
  AutologinSmsLinksResponseSchema,
  AutologinSmsSettingsSchema,
} from "@/features/autologin/schemas";

const BASE = "/api/autologin";

export function listAutologinAccounts() {
  return get(BASE, AutologinAccountsResponseSchema);
}

export function getAutologinSmsSettings() {
  return get(`${BASE}/settings`, AutologinSmsSettingsSchema);
}

export function updateAutologinSmsSettings(payload: {
  provider?: "manual" | "cdkfast" | "onlinesim";
  onlinesimKey?: string;
  onlinesimCountry?: string;
}) {
  return put(`${BASE}/settings`, AutologinSmsSettingsSchema, { body: payload });
}

export type AutologinImportProvider = "openai" | "github_copilot" | "grok" | "cursor" | "gemini" | "antigravity";

export function importAutologinBatch(payload: {
  provider: AutologinImportProvider;
  text: string;
  recordSeparator?: string;
  emailPasswordSeparator?: string;
  passwordTotpSeparator?: string;
  keepProfiles: boolean;
  smsLinks?: string;
}) {
  return post(`${BASE}/import`, AutologinImportResponseSchema, { body: payload });
}

export function getAutologinScreen(n: number) {
  return get(`${BASE}/${n}/screen?w=960`, AutologinScreenSchema, { cache: "no-store" });
}

export function deleteAutologinAccount(n: number) {
  return del(`${BASE}/${n}`, AutologinOkResponseSchema);
}

export function retryAutologin(n: number) {
  return post(`${BASE}/${n}/retry`, AutologinAccountSchema);
}

export function cancelAutologin(n: number) {
  return post(`${BASE}/${n}/cancel`, AutologinAccountSchema);
}

export function submitAutologinPhone(n: number, phone: string, replacement = false) {
  return post(`${BASE}/${n}/phone${replacement ? "?replacement=true" : ""}`, AutologinPhoneResponseSchema, {
    body: { phone },
  });
}

export function clearAutologinPhone(n: number) {
  return post(`${BASE}/${n}/phone/clear`, AutologinOkResponseSchema);
}

export function submitAutologinSms(n: number, code: string) {
  return post(`${BASE}/${n}/sms`, AutologinOkResponseSchema, { body: { code } });
}

export function addAutologinSmsLinks(text: string) {
  return post(`${BASE}/sms-links`, AutologinSmsLinksResponseSchema, { body: { text } });
}

export function controlAutologinSms(n: number, action: "refresh" | "next_link" | "retry") {
  return post(`${BASE}/${n}/sms-control`, AutologinSmsControlResponseSchema, { body: { action } });
}

export function reloadAutologin(n: number) {
  return post(`${BASE}/${n}/reload`, AutologinOkResponseSchema);
}

export function backAutologin(n: number) {
  return post(`${BASE}/${n}/back`, AutologinOkResponseSchema);
}

export function clickAutologin(n: number, x: number, y: number) {
  return post(`${BASE}/${n}/input`, AutologinOkResponseSchema, { body: { kind: "click", x, y } });
}
