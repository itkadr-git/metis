// @vitest-environment-options {"url":"https://metis.example.org/"}
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import i18n from "@/i18n";
import { ADMIN_PERMISSIONS, createSessionUser } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const base = "/api/provider-accounts/gemini/auth";
const first = { ref: "a".repeat(43), label: "Первый", billing: "free_tier", models: ["flash", "pro"] };
const second = { ref: "b".repeat(43), label: "Второй", billing: "paid_api", models: ["flash"] };
const flowId = "d".repeat(43);
const parameters = new URLSearchParams({
  client_id: "fixture.apps.googleusercontent.com", redirect_uri: location.origin + base + "/callback",
  response_type: "code", scope: "openid email https://www.googleapis.com/auth/generative-language.retriever",
  access_type: "offline", prompt: "select_account consent", state: "s".repeat(43), nonce: "n".repeat(43),
  code_challenge: "c".repeat(43), code_challenge_method: "S256",
});
const authorizationUrl = `https://accounts.google.com/o/oauth2/v2/auth?${parameters}`;
const flow = { flowId, authorizationUrl, expiresInSeconds: 600 };
const preview = { ref: "x".repeat(43), label: first.label, billing: first.billing, model: "gemini/flash" };
const prepared = { status: "prepared", model: preview.model };
const setup = { label: first.label, billing: first.billing, status: "configured", models: [preview.model] };
const enrolledAccount = { provider: "gemini", accountKey: `gemini-api-${"a".repeat(32)}`, state: "active", geminiSetup: setup };
const userSetup = () => userEvent.setup();
type User = ReturnType<typeof userSetup>;

beforeEach(async () => {
  await i18n.changeLanguage("ru");
  useAuthStore.setState({ initialized: true, authenticated: true, authMode: "standard", role: "admin", user: createSessionUser(),
    permissions: ADMIN_PERMISSIONS, canWrite: true, mustChangePassword: false, totpEnrollmentRequired: false });
});

afterEach(async () => {
  await act(async () => { await i18n.changeLanguage("en"); });
  act(() => useAuthStore.setState({ user: null, permissions: ADMIN_PERMISSIONS, canWrite: true }));
});

function mount(offer: unknown = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const projects = vi.fn();
  const cancel = vi.fn();
  server.use(
    http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [], geminiOnboarding: offer })),
    http.get(`${base}/projects`, () => { projects(); return HttpResponse.json({ projects: [first, second] }); }),
    http.post(`${base}/cancel`, async ({ request }) => { cancel(await request.json()); return HttpResponse.json({ status: "cancelled" }); }),
  );
  const view = render(<QueryClientProvider client={client}><ProviderAccountsSection /></QueryClientProvider>);
  return { client, projects, cancel, ...view };
}

async function open(user: User) {
  await screen.findByText("Аккаунтов провайдеров пока нет");
  await user.click(screen.getByTestId("provider-accounts-add"));
  const dialog = within(screen.getByRole("dialog"));
  await user.click(dialog.getByRole("combobox", { name: "Провайдер" }));
  await screen.findByRole("option", { name: "Cursor" });
  return dialog;
}

async function choose(user: User) {
  const dialog = await open(user);
  await user.click(screen.getByRole("option", { name: "Gemini API" }));
  expect(dialog.queryByLabelText("Ключ аккаунта")).toBeNull();
  expect(document.querySelector('input[type="password"]')).toBeNull();
  const project = await dialog.findByLabelText("Проект Google Cloud");
  const model = dialog.getByLabelText("Модель");
  const check = dialog.getByRole("checkbox");
  const submit = dialog.getByRole("button", { name: "Продолжить с Google" });
  expect(model).toBeDisabled();
  expect(submit).toBeDisabled();
  await user.selectOptions(project, dialog.getByRole("option", { name: "Первый" }));
  await user.selectOptions(model, "flash");
  expect(submit).toBeDisabled();
  await user.click(check);
  expect(submit).toBeEnabled();
  return { dialog, project, model, check, submit };
}

const expired = {
  ...enrolledAccount, lastRefresh: "2026-01-01T00:00:00.123456Z",
  geminiSetup: { ...setup, status: "reauth_required", models: [], canReconnect: true },
};
const reconnect = "Войти в Google заново";

function mountRenewal(choices: unknown = [first], result: () => Response = () => HttpResponse.json({ status: "reconnected", model: "flash" })) {
  const { cancel } = mount();
  const projects = vi.fn();
  const start = vi.fn();
  const poll = vi.fn();
  const unexpected = vi.fn();
  let saved = false;
  server.use(
    http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [saved ? enrolledAccount : expired], geminiOnboarding: true })),
    http.post(`${base}/reconnect/projects`, async ({ request }) => {
      projects(await request.json());
      return HttpResponse.json({ projects: choices });
    }),
    http.post(`${base}/reconnect/start`, async ({ request }) => { start(await request.json()); return HttpResponse.json(flow); }),
    http.post(`${base}/poll`, async ({ request }) => {
      poll(await request.json());
      saved = true;
      return result();
    }),
    ...["start", "source/preview", "source/confirm"].map((path) => http.post(`${base}/${path}`, () => {
      unexpected();
      return HttpResponse.error();
    })),
  );
  return { cancel, projects, start, poll, unexpected };
}

async function renew(user: User) {
  await user.click(await screen.findByRole("button", { name: reconnect }));
  const dialog = within(screen.getByRole("dialog"));
  const project = await dialog.findByLabelText("Проект Google Cloud");
  const model = dialog.getByLabelText("Модель");
  const submit = dialog.getByRole("button", { name: "Продолжить с Google" });
  expect(model).toBeDisabled();
  await user.selectOptions(project, first.ref);
  await user.selectOptions(model, "flash");
  expect(submit).toBeDisabled();
  await user.click(dialog.getByRole("checkbox", { name: /того же владельца/ }));
  await user.click(submit);
  expect(await dialog.findByRole("link")).toHaveAttribute("href", authorizationUrl);
  return dialog;
}

describe("Gemini renewal", () => {
  it("renews only the selected grant and keeps the result after inventory refresh", async () => {
    const user = userSetup();
    const { projects, start, poll, unexpected, cancel } = mountRenewal();
    await screen.findByRole("button", { name: reconnect });
    expect(projects).not.toHaveBeenCalled();
    const dialog = await renew(user);
    expect(projects).toHaveBeenCalledWith({ accountKey: expired.accountKey, lastRefresh: expired.lastRefresh });
    expect(start).toHaveBeenCalledWith({ projectRef: first.ref, model: "flash", confirmed: true });
    await waitFor(() => expect(screen.getByTestId("provider-account-row")).toHaveTextContent(preview.model), { timeout: 3500 });
    expect(dialog.getByText("Вход в Google подтверждён.")).toBeVisible();
    expect(poll).toHaveBeenCalledWith({ flowId });
    expect(unexpected).not.toHaveBeenCalled();
    expect(cancel).not.toHaveBeenCalled();
  });

  it("offers renewal only for the two eligible states with a literal permit and valid refresh", async () => {
    const { projects } = mount();
    const rows = [expired, { ...expired, accountKey: `gemini-api-${"f".repeat(32)}`, state: "reauth_required" }, ...[
      { state: "paused" }, { state: "retired" }, { state: "banned" }, { lastRefresh: null }, { accountKey: "manual" },
      { provider: "antigravity" }, ...[false, "true", undefined].map((canReconnect) => ({ geminiSetup: { ...expired.geminiSetup, canReconnect } })),
      { geminiSetup: { ...setup, canReconnect: true } },
    ].map((change, i) => ({ ...expired, accountKey: `gemini-api-${i.toString(16).repeat(32)}`, ...change }))];
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: rows, geminiOnboarding: true })));
    expect(await screen.findAllByRole("button", { name: reconnect })).toHaveLength(2);
    act(() => useAuthStore.setState({ canWrite: false }));
    expect(screen.queryByRole("button", { name: reconnect })).toBeNull();
    expect(projects).not.toHaveBeenCalled();
  });

  it.each([
    { choices: [] }, { choices: [first, second] }, { choices: [second] }, { choices: [{ ...first, billing: second.billing }] },
  ])("rejects unexpected renewal choices $choices", async ({ choices }) => {
    const { start } = mountRenewal(choices);
    await userSetup().click(await screen.findByRole("button", { name: reconnect }));
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(start).not.toHaveBeenCalled();
  });

  it.each([
    { reason: "lost", result: () => HttpResponse.error() },
    { reason: "wrong model", result: () => HttpResponse.json({ status: "reconnected", model: "pro" }) },
    { reason: "add result", result: () => HttpResponse.json({ status: "success", model: "flash" }) },
  ])("refreshes without retry on $reason", async ({ result }) => {
    const { projects, start, unexpected } = mountRenewal([first], result);
    const dialog = await renew(userSetup());
    expect(await dialog.findByRole("alert", {}, { timeout: 3500 })).toHaveTextContent("Результат входа неизвестен");
    await waitFor(() => expect(screen.getByTestId("provider-account-row")).toHaveTextContent(preview.model));
    expect(projects).toHaveBeenCalledOnce();
    expect(start).toHaveBeenCalledOnce();
    expect(unexpected).not.toHaveBeenCalled();
  });

  it("asks to refresh a stale enrollment without repeating sign-in", async () => {
    const { projects, start } = mountRenewal();
    server.use(http.post(`${base}/reconnect/projects`, () => {
      projects();
      return HttpResponse.json({ error: { code: "gemini_reconnect_unavailable", message: "private" } }, { status: 409 });
    }));
    await userSetup().click(await screen.findByRole("button", { name: reconnect }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Повторный вход недоступен. Обновите запись.");
    expect(projects).toHaveBeenCalledOnce();
    expect(start).not.toHaveBeenCalled();
  });

  it.each(["close", "operator", "permission"])("cancels the pending renewal on %s", async (reason) => {
    const user = userSetup();
    const { cancel, projects } = mountRenewal();
    await renew(user);
    if (reason === "close") await user.keyboard("{Escape}");
    else act(() => useAuthStore.setState(reason === "operator" ? { user: { ...createSessionUser(), id: "other" } } : { canWrite: false }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith({ flowId }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(projects).toHaveBeenCalledOnce();
  });
});

describe("Gemini pilot account list", () => {
  it.each([
    ["not_configured", "Источник не настроен"], ["account_inactive", "Учётная запись неактивна"],
    ["reauth_required", "Повторно подтвердите доступ"], ["not_synced", "Проверьте каталог моделей"],
    ["grant_rejected", "Gemini отклонил авторизацию"], ["project_denied", "Проверьте права на проект и включение Gemini API"],
    ["source_disabled", "Источник или модель отключены"], ["review_required", "Проверьте привязки моделей"],
  ])("describes %s separately from account state", async (status, message) => {
    mount();
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({
      accounts: [{ ...enrolledAccount, geminiSetup: { ...setup, status, models: [] } }], geminiOnboarding: true,
    })));
    const row = await screen.findByTestId("provider-account-row");
    expect(row).toHaveTextContent(message);
    expect(row).toHaveTextContent("Первый · Бесплатная квота API");
    expect(row).not.toHaveTextContent(preview.model);
  });

  it("shows Google renewal only for the rejected grant and restores the model after a fresh check", async () => {
    const { client, projects } = mount();
    const row = { ...expired, state: "reauth_required", geminiSetup: { ...expired.geminiSetup, status: "grant_rejected" } };
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [row], geminiOnboarding: true })));
    expect(await screen.findByRole("button", { name: reconnect })).toBeVisible();
    expect(screen.getByText(/Gemini отклонил авторизацию/)).toBeVisible();
    expect(screen.queryByText(preview.model)).toBeNull();
    const refresh = async (account: unknown) => {
      server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account], geminiOnboarding: true })));
      await act(async () => { await client.invalidateQueries({ queryKey: ["provider-accounts"] }); });
    };
    const denied = { ...enrolledAccount, geminiSetup: { ...setup, status: "project_denied", models: [] } };
    await refresh(denied);
    expect(await screen.findByText(/Проверьте права на проект/)).toBeVisible();
    expect(screen.queryByRole("button", { name: reconnect })).toBeNull();
    await refresh({ ...denied, geminiSetup: { ...denied.geminiSetup, models: [preview.model], canReconnect: true } });
    expect(screen.queryByRole("button", { name: reconnect })).toBeNull();
    expect(screen.queryByText(preview.model)).toBeNull();
    await refresh(enrolledAccount);
    expect(await screen.findByText(preview.model)).toBeVisible();
    expect(screen.queryByText(/Проверьте права на проект|Gemini отклонил авторизацию/)).toBeNull();
    expect(projects).not.toHaveBeenCalled();
  });

  it("restricts the summary to a current administrator, the enrolled row and a valid response", async () => {
    const { client } = mount();
    let offer = true;
    const rows = [enrolledAccount, { ...enrolledAccount, accountKey: "manual" },
      { ...enrolledAccount, provider: "antigravity" },
      { ...enrolledAccount, accountKey: `gemini-api-${"b".repeat(32)}`, state: "paused" },
      ...[{ models: [] }, { status: "unknown" }, { models: ["gemini/../private-marker"] },
        { models: [preview.model, preview.model] }, { sourceId: "private-marker" }, { billing: "unknown" },
      ].map((extra, i) => ({ ...enrolledAccount, accountKey: `gemini-api-${String(i).repeat(32)}`, geminiSetup: { ...setup, ...extra } })),
    ];
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: rows, geminiOnboarding: offer })));
    await act(async () => { await client.invalidateQueries({ queryKey: ["provider-accounts"] }); });
    expect(await screen.findAllByText(preview.model)).toHaveLength(1);
    expect(screen.getAllByTestId("provider-account-row")).toHaveLength(rows.length);
    expect(document.body.innerHTML).not.toContain("private-marker");
    act(() => useAuthStore.setState({ canWrite: false }));
    expect(screen.queryByText(preview.model)).toBeNull();
    offer = false;
    await act(async () => { await client.invalidateQueries({ queryKey: ["provider-accounts"] }); });
    act(() => useAuthStore.setState({ canWrite: true }));
    expect(screen.queryByText(preview.model)).toBeNull();
  });

  it.each([true, false])("reads back a committed model after confirmation (lost reply: %s)", async (lost) => {
    const user = userSetup();
    const { cancel } = mount();
    let saved = false;
    const writes = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: saved ? [enrolledAccount] : [], geminiOnboarding: true })),
      http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, () => HttpResponse.json({ status: "success", model: "flash" })),
      http.post(`${base}/source/preview`, () => HttpResponse.json(preview)),
      http.post(`${base}/source/confirm`, () => {
        writes(); saved = true;
        return lost ? HttpResponse.error() : HttpResponse.json(prepared);
      }),
    );
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    await user.click(await dialog.findByRole("button", { name: "Настроить источник" }, { timeout: 3500 }));
    if (lost) expect(await dialog.findByRole("alert")).toHaveTextContent("Результат настройки неизвестен");
    else expect(await dialog.findByText("Источник настроен")).toBeVisible();
    await user.click(dialog.getByRole("button", { name: "Готово" }));
    const row = await screen.findByTestId("provider-account-row");
    expect(row).toHaveTextContent("Настроенные модели проекта");
    expect(row).toHaveTextContent(preview.model);
    expect(row).toHaveTextContent("Доступ для клиентских API-ключей настраивается отдельно");
    expect(writes).toHaveBeenCalledOnce();
    expect(cancel).not.toHaveBeenCalled();
  });
});

describe("Gemini API project consent", () => {
  it.each([null, false, "true", 1])("hides the action without explicit server approval (%s)", async (offer) => {
    const { projects } = mount(offer);
    await open(userSetup());
    expect(screen.queryByRole("option", { name: "Gemini API" })).toBeNull();
    expect(projects).not.toHaveBeenCalled();
  });

  it("revokes consent when the selection changes and posts only the approved pair", async () => {
    const user = userSetup();
    const { client } = mount();
    const starts = vi.fn();
    server.use(http.post(`${base}/start`, async ({ request }) => {
      starts(await request.json());
      return HttpResponse.json({ error: { code: "gemini_project_changed", message: "private-marker" } }, { status: 409 });
    }));
    const { dialog, project, model, check, submit } = await choose(user);
    expect(dialog.getByText("Бесплатная квота API")).toBeVisible();
    await user.selectOptions(model, "pro");
    expect(check).not.toBeChecked();
    await user.click(check);
    await user.selectOptions(project, dialog.getByRole("option", { name: "Второй" }));
    expect(model).toHaveValue("");
    expect(check).not.toBeChecked();
    expect(dialog.getByText("Платный тариф API")).toBeVisible();
    expect(dialog.queryByRole("option", { name: "pro" })).toBeNull();
    await user.selectOptions(model, "flash");
    await user.click(check);
    await user.click(submit);
    expect(await dialog.findByRole("alert")).toHaveTextContent("Разрешения проекта изменились");
    expect(document.body.textContent).not.toContain("private-marker");
    expect(starts).toHaveBeenCalledExactlyOnceWith({ projectRef: second.ref, model: "flash", confirmed: true });
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    await user.click(dialog.getByRole("button", { name: "Обновить список проектов" }));
    expect(await dialog.findByLabelText("Проект Google Cloud")).toHaveValue("");
    expect(dialog.getByRole("checkbox")).not.toBeChecked();
  });

  it.each([
    ["gemini_session_changed", "Сеанс Metis изменился"],
    ["gemini_owner_busy", "Вход уже выполняется"],
    ["private-code", "Проверка недоступна"],
  ])("explains %s while loading projects", async (code, message) => {
    const user = userSetup();
    mount();
    const load = vi.fn();
    server.use(http.get(`${base}/projects`, () => {
      load();
      return HttpResponse.json({ error: { code, message: "private-marker" } }, { status: 409 });
    }));
    const dialog = await open(user);
    await user.click(screen.getByRole("option", { name: "Gemini API" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(message);
    expect(load).toHaveBeenCalledOnce();
    expect(document.body.textContent).not.toContain("private-");
    expect(dialog.queryByRole("link")).toBeNull();
  });

  it.each([
    ["gemini_owner_route_required", "Маршрут к Google"],
    ["gemini_session_changed", "Сеанс Metis изменился"],
    ["private-code", "Не удалось начать вход"],
  ])("shows a safe start failure for %s and requires fresh consent", async (code, message) => {
    const user = userSetup();
    const { projects, cancel } = mount();
    const starts = vi.fn();
    server.use(http.post(`${base}/start`, () => {
      starts();
      return HttpResponse.json({ error: { code, message: "private-marker" } }, { status: 409 });
    }));
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    expect(await dialog.findByRole("alert")).toHaveTextContent(message);
    expect(dialog.queryByRole("link")).toBeNull();
    expect(document.body.textContent).not.toContain("private-");
    await user.click(dialog.getByRole("button", { name: "Обновить список проектов" }));
    expect(await dialog.findByLabelText("Проект Google Cloud")).toHaveValue("");
    expect(dialog.getByRole("checkbox")).not.toBeChecked();
    expect(dialog.getByRole("button", { name: "Продолжить с Google" })).toBeDisabled();
    expect(starts).toHaveBeenCalledOnce();
    expect(projects).toHaveBeenCalledTimes(2);
    expect(cancel).not.toHaveBeenCalled();
  });

  it.each([
    ["gemini_quota_exhausted", "Квота проекта Gemini исчерпана"],
    ["gemini_rate_limited", "Слишком много запросов к Gemini"],
    ["private-code", "Проверьте список учётных записей"],
  ])("ends polling on %s and removes the handoff", async (code, message) => {
    const user = userSetup();
    const { cancel } = mount();
    const poll = vi.fn();
    server.use(http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, () => {
        poll();
        return HttpResponse.json({ error: { code, message: "private-marker" } }, { status: 409 });
      }));
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    expect(await dialog.findByRole("link", { name: "Открыть Google" })).toBeVisible();
    expect(await dialog.findByRole("alert", {}, { timeout: 3500 })).toHaveTextContent(message);
    expect(dialog.queryByRole("link")).toBeNull();
    expect(dialog.queryByText(/Учётная запись сохранена/)).toBeNull();
    expect(document.body.textContent).not.toContain("private-");
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId }));
    expect(poll).toHaveBeenCalledOnce();
  });

  it("displays success only after confirmed enrollment and clears temporary data", async () => {
    const user = userSetup();
    const { client, cancel } = mount();
    const poll = vi.fn();
    server.use(http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, async ({ request }) => { poll(await request.json()); return HttpResponse.json({ status: "success", model: "flash" }); }),
      http.post(`${base}/source/preview`, () => HttpResponse.json(preview)));
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    const link = await dialog.findByRole("link", { name: "Открыть Google" });
    expect(link).toHaveAttribute("href", authorizationUrl);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(dialog.queryByText(/Учётная запись сохранена/)).toBeNull();
    expect(await dialog.findByText(/Учётная запись сохранена/, {}, { timeout: 3500 })).toBeVisible();
    expect(dialog.getByText(/Доступ для клиентских API-ключей/)).toBeVisible();
    expect(poll).toHaveBeenCalledExactlyOnceWith({ flowId });
    expect(await dialog.findByRole("button", { name: "Настроить источник" })).toBeVisible();
    expect(dialog.getByText(preview.model)).toBeVisible();
    expect(dialog.getByText(first.label)).toBeVisible();
    expect(dialog.getByText("Бесплатная квота API")).toBeVisible();
    for (const hidden of [flowId, preview.ref, authorizationUrl]) {
      expect(document.body.innerHTML).not.toContain(hidden);
      expect(JSON.stringify(client.getQueryCache().getAll().map((query) => query.state.data))).not.toContain(hidden);
    }
    await user.click(dialog.getByRole("button", { name: "Завершить без настройки" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(cancel).not.toHaveBeenCalled();
    expect(client.getMutationCache().getAll()).toHaveLength(0);
  });

  it("requires a fresh preview and a deliberate second click after a conflict", async () => {
    const user = userSetup();
    const { client, cancel, projects } = mount();
    const previews = vi.fn();
    const writes = vi.fn();
    const fresh = "z".repeat(43);
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    server.use(
      http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, () => HttpResponse.json({ status: "success", model: "flash" })),
      http.post(`${base}/source/preview`, async ({ request }) => {
        previews(await request.json());
        return HttpResponse.json(previews.mock.calls.length === 1 ? preview : { ...preview, ref: fresh });
      }),
      http.post(`${base}/source/confirm`, async ({ request }) => {
        writes(await request.json());
        if (writes.mock.calls.length === 1) return HttpResponse.json({ error: {
          code: "gemini_source_assigned", message: "private-marker",
        } }, { status: 409 });
        await pending;
        return HttpResponse.json(prepared);
      }),
    );
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    const action = { name: "Настроить источник" };
    const button = await dialog.findByRole("button", action, { timeout: 3500 });
    expect(previews).toHaveBeenCalledExactlyOnceWith({ flowId });
    expect(writes).not.toHaveBeenCalled();
    await user.click(button);
    expect(await dialog.findByRole("alert")).toHaveTextContent("Источник уже назначен API-ключам");
    expect(dialog.getByText(/Учётная запись сохранена/)).toBeVisible();
    expect(document.body.innerHTML).not.toContain("private-marker");
    expect(dialog.queryByRole("button", action)).toBeNull();
    expect(writes).toHaveBeenCalledExactlyOnceWith({ ref: preview.ref, confirmed: true });
    await user.click(dialog.getByRole("button", { name: "Обновить данные" }));
    const again = await dialog.findByRole("button", action);
    expect(previews).toHaveBeenCalledTimes(2);
    expect(writes).toHaveBeenCalledOnce();
    await user.dblClick(again);
    await waitFor(() => expect(writes).toHaveBeenCalledTimes(2));
    expect(writes).toHaveBeenLastCalledWith({ ref: fresh, confirmed: true });
    expect(dialog.queryByText("Источник настроен")).toBeNull();
    await act(async () => release());
    expect(await dialog.findByText("Источник настроен")).toBeVisible();
    expect(dialog.getByText(preview.model)).toBeVisible();
    expect(dialog.getByText(/Доступ для клиентских API-ключей/)).toBeVisible();
    expect(dialog.queryByRole("button", action)).toBeNull();
    await user.click(dialog.getByRole("button", { name: "Готово" }));
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    expect(projects).toHaveBeenCalledOnce();
    expect(cancel).not.toHaveBeenCalled();
  });

  it.each(["preview", "expired", "mismatch", "lost"])('keeps the saved account after %s and never resends', async (mode) => {
    const user = userSetup();
    const { cancel } = mount();
    const writes = vi.fn();
    const starts = vi.fn();
    server.use(
      http.post(`${base}/start`, () => { starts(); return HttpResponse.json(flow); }),
      http.post(`${base}/poll`, () => HttpResponse.json({ status: "success", model: "flash" })),
      http.post(`${base}/source/preview`, () => HttpResponse.json(mode === "preview" ? { ...preview, label: "private-marker" } : preview)),
      http.post(`${base}/source/confirm`, () => {
        writes();
        if (mode === "lost") return HttpResponse.error();
        if (mode === "expired") return HttpResponse.json({ error: {
          code: "gemini_source_offer_expired", message: "private-marker",
        } }, { status: 404 });
        return HttpResponse.json({ ...prepared, model: "private-marker" });
      }),
    );
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    const action = { name: "Настроить источник" };
    if (mode !== "preview") await user.click(await dialog.findByRole("button", action, { timeout: 3500 }));
    const message = mode === "preview" ? "Не удалось загрузить настройки" :
      mode === "expired" ? "Время подтверждения истекло" : "Результат настройки неизвестен";
    expect(await dialog.findByRole("alert", {}, { timeout: 3500 })).toHaveTextContent(message);
    expect(dialog.getByText(/Учётная запись сохранена/)).toBeVisible();
    expect(dialog.queryByText("Источник настроен")).toBeNull();
    expect(dialog.queryByRole("button", action)).toBeNull();
    expect(Boolean(dialog.queryByRole("button", { name: "Обновить данные" }))).toBe(mode === "preview");
    expect(document.body.innerHTML).not.toContain("private-marker");
    expect(writes).toHaveBeenCalledTimes(mode === "preview" ? 0 : 1);
    expect(starts).toHaveBeenCalledOnce();
    expect(cancel).not.toHaveBeenCalled();
  });

  it.each(["close", "permission", "provider"])('drops a late preview after %s without cancelling enrollment', async (action) => {
    const user = userSetup();
    const { cancel } = mount();
    const writes = vi.fn();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const requested = vi.fn();
    server.use(
      http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, () => HttpResponse.json({ status: "success", model: "flash" })),
      http.post(`${base}/source/preview`, async () => { requested(); await pending; return HttpResponse.json(preview); }),
      http.post(`${base}/source/confirm`, () => { writes(); return HttpResponse.json(prepared); }),
    );
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    await waitFor(() => expect(requested).toHaveBeenCalledOnce(), { timeout: 3500 });
    if (action === "permission") act(() => useAuthStore.setState({ canWrite: false, permissions: ["conversations:read:all"] }));
    if (action === "close") await user.keyboard("{Escape}");
    if (action === "provider") {
      await user.click(dialog.getByRole("combobox", { name: "Провайдер" }));
      await user.click(await screen.findByRole("option", { name: "Grok" }));
    }
    await act(async () => release());
    expect(screen.queryByRole("button", { name: "Настроить источник" })).toBeNull();
    expect(cancel).not.toHaveBeenCalled();
    expect(writes).not.toHaveBeenCalled();
  });

  it("rejects an expired preview even if the tab's timer has not run", async () => {
    const user = userSetup();
    mount();
    const writes = vi.fn();
    server.use(
      http.post(`${base}/start`, () => HttpResponse.json(flow)),
      http.post(`${base}/poll`, () => HttpResponse.json({ status: "success", model: "flash" })),
      http.post(`${base}/source/preview`, () => HttpResponse.json(preview)),
      http.post(`${base}/source/confirm`, () => { writes(); return HttpResponse.json(prepared); }),
    );
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    const button = await dialog.findByRole("button", { name: "Настроить источник" }, { timeout: 3500 });
    const clock = vi.spyOn(Date, "now").mockReturnValue(Date.now() + 301_000);
    try {
      await user.click(button);
      expect(await dialog.findByRole("alert")).toHaveTextContent("Время подтверждения истекло");
      expect(writes).not.toHaveBeenCalled();
    } finally {
      clock.mockRestore();
    }
  });

  it.each([authorizationUrl.replace("accounts.google.com", "accounts.google.com.example.org"),
    authorizationUrl + "&state=extra", authorizationUrl.replace("S256", "plain"),
    authorizationUrl.replace("generative-language.retriever", "cloud-platform"),
    authorizationUrl.replace("%2Fcallback", "%2Fother"),
  ])("rejects unsafe handoffs", async (unsafe) => {
    const user = userSetup(); const { cancel } = mount();
    server.use(http.post(`${base}/start`, () => HttpResponse.json({ ...flow, authorizationUrl: unsafe })));
    const { dialog, submit } = await choose(user);
    await user.click(submit);
    expect(await dialog.findByRole("alert")).toBeVisible();
    expect(dialog.queryByRole("link")).toBeNull();
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId }));
  });

  it.each(["close", "permission", "provider"])('discards a late reply on %s', async (action) => {
    const user = userSetup(); const { cancel } = mount();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const started = vi.fn();
    server.use(http.post(`${base}/start`, async () => { started(); await pending; return HttpResponse.json(flow); }));
    const { dialog, submit } = await choose(user);
    await user.click(submit); await waitFor(() => expect(started).toHaveBeenCalledOnce());
    if (action === "permission") act(() => useAuthStore.setState({ canWrite: false, permissions: ["conversations:read:all"] }));
    if (action === "close") await user.keyboard("{Escape}");
    if (action === "provider") {
      await user.click(dialog.getByRole("combobox", { name: "Провайдер" }));
      await user.click(await screen.findByRole("option", { name: "Grok" }));
      expect(dialog.getByLabelText("Access-токен")).toHaveValue("");
    }
    await act(async () => { release(); });
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId }));
    expect(screen.queryByRole("link", { name: "Открыть Google" })).toBeNull();
  });
});
