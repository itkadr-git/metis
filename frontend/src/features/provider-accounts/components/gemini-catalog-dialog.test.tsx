// @vitest-environment-options {"url":"https://metis.example.org/"}
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import i18n, { SUPPORTED_LANGUAGES } from "@/i18n";
import { ADMIN_PERMISSIONS, createApiKey, createSessionUser } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const path = "/api/provider-accounts/gemini/auth/access";
const clientPath = "/api/gemini-pilot/v1/models";
const key = createApiKey({ id: "00000000-0000-4000-8000-000000000001", name: "Landman", allowedModels: null });
const other = createApiKey({ id: "00000000-0000-4000-8000-000000000002", name: "Editor", isActive: false });
const accountKey = `gemini-api-${"a".repeat(32)}`;
const model = "gemini/flash";
const setup = { label: "Команда", billing: "free_tier", models: [model, "gemini/pro"], status: "configured" };
const account = { provider: "gemini", accountKey, state: "active", geminiSetup: setup };
const ref = "q".repeat(43);
const preview = { label: setup.label, billing: setup.billing, ref, model, expiresInSeconds: 300 };
const granted = { status: "granted", model, expiresInSeconds: 900 };
const open = "Каталог для клиента";
const confirm = "Показать модель клиенту";
const review = "Проверить выбор";
const revoke = "Отозвать доступ";
const withdraw = "Подтвердить отзыв";
const button = (name: string) => screen.getByRole("button", { name });
const previous = useAuthStore.getState();

beforeEach(async () => {
  await i18n.changeLanguage("ru");
  useAuthStore.setState({ initialized: true, authenticated: true, authMode: "standard", role: "admin", user: createSessionUser(),
    permissions: ADMIN_PERMISSIONS, canWrite: true, mustChangePassword: false, totpEnrollmentRequired: false });
});

afterEach(async () => {
  vi.restoreAllMocks();
  act(() => useAuthStore.setState(previous));
  await act(async () => { await i18n.changeLanguage("en"); });
});

function mount(offer = true, row = account) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const reads = vi.fn();
  const writes: unknown[] = [];
  server.use(
    http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [row], geminiOnboarding: offer })),
    http.get("/api/api-keys/", () => { reads(); return HttpResponse.json([key, other]); }),
    http.post(`${path}/:action`, async ({ request, params }) => {
      writes.push([params.action, await request.json()]);
      if (params.action === "preview") return HttpResponse.json(preview);
      if (params.action === "confirm") return HttpResponse.json(granted);
      return HttpResponse.json({ status: "revoked" });
    }),
  );
  render(<QueryClientProvider client={client}><ProviderAccountsSection provider="gemini" /></QueryClientProvider>);
  return { client, reads, writes, user: userEvent.setup() };
}

async function select(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: open }));
  const dialog = within(screen.getByRole("dialog", { name: "Доступ к каталогу Gemini" }));
  const picker = await dialog.findByRole("combobox", { name: "API-ключ" });
  expect(picker).toHaveValue("");
  await user.selectOptions(picker, key.id);
  expect(button(review)).toBeDisabled();
  await user.selectOptions(dialog.getByRole("combobox", { name: "Модель" }), model);
  return dialog;
}

describe("Gemini pilot catalog", () => {
  it("reviews a prepared choice before granting and revokes separately after reopening", async () => {
    const { user, client, reads, writes } = mount();
    await screen.findByTestId("provider-account-row");
    expect(reads).not.toHaveBeenCalled();
    const dialog = await select(user);
    expect(writes).toEqual([]);
    await user.click(button(review));
    const submit = await dialog.findByRole("button", { name: confirm });
    expect(writes).toEqual([["preview", { apiKeyId: key.id, accountKey, model }]]);
    expect(screen.getByRole("dialog")).toHaveTextContent("Команда");
    expect(screen.getByRole("dialog")).toHaveTextContent("Бесплатная квота API");
    expect(screen.getByRole("dialog")).toHaveTextContent("Landman");
    expect(document.body.innerHTML + location.href + JSON.stringify(localStorage) + JSON.stringify(sessionStorage)).not.toContain(ref);
    expect(JSON.stringify(client.getQueriesData({}))).not.toContain(ref);
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    await user.dblClick(submit);
    expect(await dialog.findByText(/Доступ к каталогу выдан/)).toBeVisible();
    expect(dialog.getByText(clientPath)).toBeVisible();
    expect(writes.slice(1)).toEqual([["confirm", { ref, confirmed: true }]]);
    await user.keyboard("{Escape}");
    await user.click(button(open));
    await user.selectOptions(await screen.findByRole("combobox", { name: "API-ключ" }), key.id);
    await user.click(button(revoke));
    expect(writes).toHaveLength(2);
    await user.click(button(withdraw));
    expect(await screen.findByText(/Временный доступ к каталогу отозван/)).toBeVisible();
    expect(writes.slice(2)).toEqual([["revoke", { apiKeyId: key.id, confirmed: true }]]);
    expect(reads).toHaveBeenCalledTimes(2);
  });

  it.each(["api_keys:read:all", "api_keys:assign:all", "accounts:write:all"])("requires %s", async (grant) => {
    useAuthStore.setState({ permissions: ADMIN_PERMISSIONS.filter((item) => item !== grant) });
    const { reads } = mount();
    await screen.findByTestId("provider-account-row");
    expect(screen.queryByText(open)).toBeNull();
    expect(reads).not.toHaveBeenCalled();
  });

  it.each(["ordinary", "paused", "manual", "unconfigured"])("omits catalog controls for %s data", async (kind) => {
    const { reads } = mount(kind !== "ordinary", { ...account,
      state: kind === "paused" ? "paused" : account.state,
      accountKey: kind === "manual" ? "manual" : accountKey,
      geminiSetup: kind === "unconfigured" ? { ...setup, status: "not_configured", models: [] } : setup,
    });
    await screen.findByTestId("provider-account-row");
    expect(screen.queryByText(open)).toBeNull();
    expect(reads).not.toHaveBeenCalled();
  });

  it.each([{ label: "Смена" }, { billing: "paid_api" }, { model: "gemini/pro" }, { ref: "x" },
    { expiresInSeconds: 301 }, { extra: "private-marker" }])("rejects an inconsistent preview %o", async (change) => {
    const { user } = mount();
    server.use(http.post(`${path}/preview`, () => HttpResponse.json({ ...preview, ...change })));
    await select(user);
    await user.click(button(review));
    await screen.findByRole("alert");
    expect(screen.queryByText(confirm)).toBeNull();
    expect(document.body.innerHTML).not.toContain("private-marker");
  });

  it("discards a review on selection changes, loss of permissions and close", async () => {
    const { user, writes } = mount();
    await select(user);
    await user.click(button(review));
    await screen.findByRole("button", { name: confirm });
    await user.click(button("Изменить выбор"));
    await user.selectOptions(screen.getByRole("combobox", { name: "API-ключ" }), other.id);
    expect(button(review)).toBeDisabled();
    expect(screen.queryByText(confirm)).toBeNull();
    await user.click(button(revoke));
    await user.click(button("Отмена"));
    expect(screen.queryByText(withdraw)).toBeNull();
    act(() => useAuthStore.setState({ permissions: [] }));
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() => useAuthStore.setState({ permissions: ADMIN_PERMISSIONS }));
    await screen.findByRole("button", { name: open });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(writes).toHaveLength(1);
  });

  it("cannot submit a preview past the local deadline", async () => {
    const { user, writes } = mount();
    await select(user);
    await user.click(button(review));
    const submit = await screen.findByRole("button", { name: confirm });
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 301_000);
    await user.click(submit);
    expect(await screen.findByText(/Время подтверждения истекло/)).toBeVisible();
    expect(writes).toHaveLength(1);
  });

  it.each(["lost", "mismatch", "revoke"])("reports unknown outcome for %s without replay", async (failure) => {
    const { user } = mount();
    const sent = vi.fn();
    const action = failure === "revoke" ? "revoke" : "confirm";
    server.use(http.post(`${path}/${action}`, () => {
      sent();
      return failure === "mismatch" ? HttpResponse.json({ ...granted, model: "gemini/pro" }) : HttpResponse.error();
    }));
    await select(user);
    await user.click(button(action === "confirm" ? review : revoke));
    await user.click(await screen.findByRole("button", { name: action === "confirm" ? confirm : withdraw }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Результат операции неизвестен");
    expect(screen.queryByText(confirm)).toBeNull();
    expect(screen.queryByText(withdraw)).toBeNull();
    expect(sent).toHaveBeenCalledOnce();
  });

  it("late previews cannot enter a reopened dialog", async () => {
    const { user } = mount();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const sent = vi.fn();
    server.use(http.post(`${path}/preview`, async () => { sent(); await pending; return HttpResponse.json(preview); }));
    try {
      await select(user);
      await user.click(button(review));
      await waitFor(() => expect(sent).toHaveBeenCalledOnce());
      await user.keyboard("{Escape}");
      await select(user);
    } finally {
      await act(async () => release());
    }
    expect(screen.queryByText(confirm)).toBeNull();
    expect(button(review)).toBeEnabled();
  });

  it.each(["operator", "offer", "model", "permission", "key"])("drops the review after a change of %s", async (change) => {
    const { user, client, writes } = mount();
    await select(user);
    await user.click(button(review));
    await screen.findByRole("button", { name: confirm });
    if (change === "permission") {
      act(() => useAuthStore.setState({ permissions: ADMIN_PERMISSIONS.filter((item) => item !== "api_keys:assign:all") }));
    } else if (change === "operator") {
      act(() => useAuthStore.setState({ user: createSessionUser({ id: "second-admin" }) }));
    } else if (change === "key") {
      server.use(http.get("/api/api-keys/", () => HttpResponse.json([{ ...key, isActive: false }])));
      await act(async () => { await client.invalidateQueries({ queryKey: ["api-keys", "list"] }); });
      await screen.findByText(/Ключ отключён/);
    } else {
      const changed = { ...account, geminiSetup: { ...setup, models: ["gemini/pro"] } };
      server.use(http.get("/api/provider-accounts", () => HttpResponse.json({
        accounts: [change === "model" ? changed : account], geminiOnboarding: change !== "offer",
      })));
      await act(async () => { await client.invalidateQueries({ queryKey: ["provider-accounts"] }); });
    }
    await waitFor(() => expect(screen.queryByText(confirm)).toBeNull());
    if (change !== "key") expect(screen.queryByRole("dialog")).toBeNull();
    expect(writes).toHaveLength(1);
  });

  it("hides stale keys on failure and reloads an empty key inventory on request", async () => {
    const { user, writes } = mount();
    await select(user);
    await user.keyboard("{Escape}");
    server.use(http.get("/api/api-keys/", () => HttpResponse.error()));
    await user.click(button(open));
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить API-ключи");
    expect(screen.queryByText(/Landman/)).toBeNull();
    server.use(http.get("/api/api-keys/", () => HttpResponse.json([])));
    await user.click(button("Повторить"));
    expect(await screen.findByText("API-ключи пока не созданы")).toBeVisible();
    expect(writes).toHaveLength(0);
  });

  it.each(["confirm", "revoke"])("keeps the %s result when an older key refresh fails", async (action) => {
    const { user, client } = mount();
    const reading = vi.fn();
    const writing = vi.fn();
    let failRead!: () => void;
    let finishWrite!: () => void;
    const refreshing = new Promise<void>((resolve) => { failRead = resolve; });
    const changing = new Promise<void>((resolve) => { finishWrite = resolve; });
    await select(user);
    await user.click(button(action === "confirm" ? review : revoke));
    const submit = await screen.findByRole("button", { name: action === "confirm" ? confirm : withdraw });
    server.use(
      http.get("/api/api-keys/", async () => { reading(); await refreshing; return HttpResponse.error(); }),
      http.post(`${path}/${action}`, async () => {
        writing();
        await changing;
        return action === "confirm" ? HttpResponse.error() : HttpResponse.json({ status: "revoked" });
      }),
    );
    const refresh = client.invalidateQueries({ queryKey: ["api-keys", "list"] });
    try {
      await waitFor(() => expect(reading).toHaveBeenCalledOnce());
      await user.click(submit);
      await waitFor(() => expect(writing).toHaveBeenCalledOnce());
      await user.keyboard("{Escape}");
      await act(async () => { failRead(); await refresh; });
      expect(client.getQueryCache().find({ queryKey: ["api-keys", "list"], exact: false })?.state.status).toBe("error");
      expect(screen.getByRole("dialog")).toHaveTextContent("Выполняется запрос");
    } finally {
      await act(async () => { failRead(); finishWrite(); await refresh; });
    }
    expect(await screen.findByText(action === "confirm" ? /Результат операции неизвестен/ : /Временный доступ к каталогу отозван/)).toBeVisible();
    expect(screen.getByRole("dialog")).toHaveTextContent("Landman");
    if (action === "confirm") expect(button(revoke)).toBeEnabled();
    expect(writing).toHaveBeenCalledOnce();
  });

  it.each([403, 409])("distinguishes explicit rejection %i from a lost reply", async (status) => {
    const { user, writes } = mount();
    server.use(http.post(`${path}/confirm`, () => HttpResponse.json({ error: {
      code: status === 409 ? "gemini_catalog_access_unavailable" : "permission_denied", message: "private-marker",
    } }, { status })));
    await select(user);
    await user.click(button(review));
    await user.click(await screen.findByRole("button", { name: confirm }));
    expect(await screen.findByRole("alert")).toHaveTextContent(status === 409 ? "Проверьте срок действия ключа" : "Сеанс Metis изменился");
    expect(document.body.innerHTML).not.toContain("private-marker");
    expect(screen.queryByText(confirm)).toBeNull();
    expect(writes).toHaveLength(1);
  });

  it.each(SUPPORTED_LANGUAGES)("has complete catalog messages in %s", (locale) => {
    const messages = i18n.getResourceBundle(locale, "translation");
    const keys = Object.keys(i18n.getResourceBundle("en", "translation")).filter((k) => k.startsWith("providerAccounts.geminiAccess."));
    expect(keys).toHaveLength(18);
    for (const k of keys) expect(messages[k], k).toBeTruthy();
  });
});
