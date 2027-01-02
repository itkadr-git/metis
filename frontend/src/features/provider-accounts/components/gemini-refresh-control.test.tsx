// @vitest-environment-options {"url":"https://metis.example.org/"}
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import i18n from "@/i18n";
import { ADMIN_PERMISSIONS, createSessionUser } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const path = "/api/provider-accounts/gemini/auth/catalog/refresh";
const setup = { label: "Первый", billing: "free_tier", status: "project_denied", models: [], refreshRef: "a".repeat(64) };
const row = { provider: "gemini", accountKey: `gemini-api-${"a".repeat(32)}`, state: "active", lastRefresh: "2027-01-01T10:00:00Z", geminiSetup: setup };
const button = "Проверить каталог";

beforeEach(async () => {
  await i18n.changeLanguage("ru");
  useAuthStore.setState({ initialized: true, authenticated: true, authMode: "standard", role: "admin", user: createSessionUser(),
    permissions: ADMIN_PERMISSIONS, canWrite: true, mustChangePassword: false, totpEnrollmentRequired: false });
});

afterEach(async () => {
  cleanup();
  await act(async () => { await i18n.changeLanguage("en"); });
  act(() => useAuthStore.setState({ user: null, canWrite: true, permissions: ADMIN_PERMISSIONS }));
});

function deferredResponse() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((complete) => { resolve = complete; });
  return { promise, resolve };
}

function mount(reply: () => Promise<Response>, accounts: unknown[] = [row]) {
  const query = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const sent = vi.fn();
  const listed = vi.fn();
  let saved = false;
  server.use(
    http.get("/api/provider-accounts", () => {
      listed();
      const restored = { ...row, geminiSetup: { ...setup, status: "configured", models: ["gemini/flash"], refreshRef: "b".repeat(64) } };
      return HttpResponse.json({ accounts: saved ? [restored] : accounts, geminiOnboarding: true });
    }),
    http.post(path, async ({ request }) => {
      sent(await request.json());
      const response = await reply();
      saved = response.ok || response.type === "error";
      return response;
    }),
  );
  render(<QueryClientProvider client={query}><ProviderAccountsSection /></QueryClientProvider>);
  return { sent, listed, query };
}

describe("Gemini saved inventory", () => {
  it("checks only the selected account once and reads back the new setup", async () => {
    const gate = deferredResponse();
    const { sent, listed } = mount(() => gate.promise);
    const check = await screen.findByRole("button", { name: button });
    expect(sent).not.toHaveBeenCalled();
    fireEvent.click(check); fireEvent.click(check);
    await waitFor(() => expect(sent).toHaveBeenCalledOnce());
    expect(check).toBeDisabled();
    expect(sent).toHaveBeenCalledWith({ accountKey: row.accountKey, ref: setup.refreshRef, confirmed: true });
    gate.resolve(HttpResponse.json({ status: "checked", permittedModels: 1 }));
    expect(await screen.findByText("gemini/flash")).toBeVisible();
    expect(await screen.findByText("Подтверждено моделей: 1")).toBeVisible();
    expect(listed).toHaveBeenCalledTimes(2);
    expect(sent).toHaveBeenCalledOnce();
  });

  it.each(["lost", "malformed"])('rereads the list after a %s reply without repeating the check', async (variant) => {
    const { sent } = mount(async () => variant === "lost" ? HttpResponse.error() : HttpResponse.json({ status: "checked", permittedModels: 999, private: "private-marker" }));
    fireEvent.click(await screen.findByRole("button", { name: button }));
    expect(await screen.findByText("gemini/flash")).toBeVisible();
    expect(await screen.findByText(/Результат проверки неизвестен/)).toBeVisible();
    expect(document.body.innerText ?? document.body.textContent).not.toContain("private-marker");
    expect(sent).toHaveBeenCalledOnce();
  });

  it("keeps status and controls scoped to eligible rows and the current operator", async () => {
    const gate = deferredResponse();
    const accounts = [row, ...[
      { state: "paused" }, { provider: "antigravity" }, { geminiSetup: { ...setup, status: "grant_rejected" } },
      { geminiSetup: { ...setup, status: "reauth_required" } }, { geminiSetup: { ...setup, refreshRef: "not-valid" } },
      { geminiSetup: { ...setup, refreshRef: undefined } },
    ].map((extra, i) => ({ ...row, accountKey: `gemini-api-${String(i).repeat(32)}`, ...extra }))];
    const { sent, listed, query } = mount(() => gate.promise, accounts);
    const check = await screen.findByRole("button", { name: button });
    fireEvent.click(check);
    await waitFor(() => expect(sent).toHaveBeenCalledOnce());
    act(() => useAuthStore.setState({ canWrite: false }));
    gate.resolve(HttpResponse.json({ status: "checked", permittedModels: 1 }));
    await waitFor(() => {
      expect(listed).toHaveBeenCalledTimes(2);
      expect(query.isFetching()).toBe(0);
      expect(screen.getAllByTestId("provider-account-row")).toHaveLength(1);
    });
    expect(screen.queryByRole("button", { name: button })).toBeNull();
    expect(screen.queryByText(/Подтверждено моделей|gemini\/flash/)).toBeNull();
  });

  it("shows a project denial just once when the refreshed row already explains it", async () => {
    const { sent, listed } = mount(async () => HttpResponse.json({
      error: { code: "gemini_project_denied", message: "private-marker" },
    }, { status: 409 }));
    const check = await screen.findByRole("button", { name: button });
    fireEvent.click(check);
    await waitFor(() => {
      expect(listed).toHaveBeenCalledTimes(2);
      expect(check).toBeEnabled();
    });
    expect(screen.getAllByText(/Проверьте права на проект/)).toHaveLength(1);
    expect(sent).toHaveBeenCalledOnce();
  });

  it("uses a localized error instead of the provider diagnostic", async () => {
    const { listed, sent } = mount(async () => HttpResponse.json({ error: { code: "gemini_rate_limited", message: "private-marker" } }, { status: 409 }));
    fireEvent.click(await screen.findByRole("button", { name: button }));
    expect(await screen.findByText(/Слишком много запросов к Gemini/)).toBeVisible();
    expect(listed).toHaveBeenCalledTimes(2);
    expect(sent).toHaveBeenCalledOnce();
    expect(document.body.textContent).not.toContain("private-marker");
  });
});
