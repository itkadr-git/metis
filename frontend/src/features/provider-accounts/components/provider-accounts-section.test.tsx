import { QueryClient, QueryClientProvider, onlineManager } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import i18n from "@/i18n";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { listProviderAccounts } from "@/features/provider-accounts/api";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  ADMIN_PERMISSIONS,
  OPERATOR_PERMISSIONS,
  createProviderAccount,
} from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { formatDateTimeInline } from "@/utils/formatters";

const READ_ONLY_PERMISSIONS = ["read", "accounts:read:all", "conversations:read:all", "dashboard:read:all"];

type StoredAccount = ReturnType<typeof createProviderAccount>;

function storedAccountsState(initial: StoredAccount[] = []) {
  let accounts = [...initial];
  const listRequests: (string | null)[] = [];
  return {
    get accounts() {
      return accounts;
    },
    listRequests,
    add(account: StoredAccount) {
      accounts.push(account);
    },
    handlers: [
      http.get("/api/provider-accounts", ({ request }) => {
        const provider = new URL(request.url).searchParams.get("provider");
        listRequests.push(provider);
        return HttpResponse.json({
          accounts: provider ? accounts.filter((a) => a.provider === provider) : accounts,
        });
      }),
      http.post("/api/provider-accounts/onboard", async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        const account = createProviderAccount({
          provider: String(body.provider),
          accountKey: String(body.accountKey),
          email: (body.email as string | null) ?? null,
          displayName: (body.displayName as string | null) ?? null,
        });
        const exists = accounts.some(
          (a) => a.provider === account.provider && a.accountKey === account.accountKey,
        );
        accounts = exists ? accounts : [...accounts, account];
        return HttpResponse.json({ account, created: !exists, previousState: null });
      }),
      http.delete("/api/provider-accounts/:provider/:accountKey", ({ params }) => {
        const { provider, accountKey } = params as { provider: string; accountKey: string };
        const exists = accounts.some((a) => a.provider === provider && a.accountKey === accountKey);
        accounts = accounts.filter((a) => !(a.provider === provider && a.accountKey === accountKey));
        return HttpResponse.json({
          provider,
          accountKey,
          status: exists ? "deleted" : "absent",
          removed: exists,
        });
      }),
    ],
  };
}

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ProviderAccountsSection />
    </QueryClientProvider>,
  );
  return { ...view, queryClient };
}

beforeEach(() => {
  useAuthStore.setState({
    initialized: true,
    authenticated: true,
    role: "admin",
    permissions: ADMIN_PERMISSIONS,
    canWrite: true,
  });
});

afterEach(async () => {
  if (i18n.language !== "en") await act(async () => { await i18n.changeLanguage("en"); });
  onlineManager.setOnline(true);
  server.resetHandlers();
});

async function selectCursor(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByTestId("provider-accounts-add"));
  await user.click(screen.getByRole("combobox", { name: "Provider" }));
  await user.click(await screen.findByRole("option", { name: "Cursor" }));
}

async function openCursorForm(user: ReturnType<typeof userEvent.setup>) {
  await selectCursor(user);
  await user.click(screen.getByRole("button", { name: "With a personal key" }));
  return screen.getByLabelText("Cursor user API key");
}

const browserUrl = `https://cursor.com/loginDeepControl?challenge=${"B".repeat(43)}&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk`;
const browserFlowId = "f".repeat(43);
const cursorUsage = {
  billingCycleStartMs: null, billingCycleEndMs: null, enabled: true, spendLimitUsage: null,
  planUsage: { totalSpend: null, includedSpend: null, bonusSpend: null, remaining: null, limit: null,
    remainingBonus: null, autoPercentUsed: null, apiPercentUsed: null, totalPercentUsed: null },
};
const cursorModelQueries = [["model-sources", "list"], ["models"], ["api-keys", "list"]];
const cursorSetup = {
  status: "configured" as const,
  sourceId: "src_cursor_subscription",
  models: ["cursor/fixture-model", "cursor/fixture-fast"],
  lastSuccessAt: "2026-01-01T00:00:00Z",
};

function seedModelQueries(client: QueryClient) {
  for (const key of cursorModelQueries) client.setQueryData(key, []);
}

async function expectModelQueriesInvalidated(client: QueryClient) {
  await waitFor(() => {
    for (const key of cursorModelQueries) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  });
}

describe("ProviderAccountsSection", () => {
  it("offers browser approval by default in Russian and cancels when switching to the personal key", async () => {
    await i18n.changeLanguage("ru");
    const user = userEvent.setup();
    const start = vi.fn();
    const cancel = vi.fn();
    const link = browserUrl;
    server.use(...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/auth/start", async ({ request }) => {
        start(await request.json());
        return HttpResponse.json({ flowId: browserFlowId, verificationUrl: link, intervalSeconds: 2, expiresInSeconds: 30 });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", async ({ request }) => {
        cancel(await request.json());
        return HttpResponse.json({ status: "cancelled" });
      }),
    );
    renderSection();
    await user.click(screen.getByRole("button", { name: "Добавить аккаунт провайдера" }));
    await user.click(screen.getByRole("combobox", { name: "Провайдер" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    expect(screen.queryByLabelText("Личный API-ключ Cursor")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Войти в Cursor" }));
    const approval = await screen.findByRole("link", { name: "Открыть Cursor" });
    expect(approval).toHaveAttribute("href", link);
    expect(approval).toHaveAttribute("target", "_blank");
    expect(approval).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByRole("button", { name: "Отменить вход" })).toBeVisible();
    expect(start).toHaveBeenCalledExactlyOnceWith({});
    expect(screen.getByRole("dialog")).not.toHaveTextContent(browserFlowId);
    await user.click(screen.getByRole("button", { name: "По личному ключу" }));
    expect(screen.getByLabelText("Личный API-ключ Cursor")).toHaveValue("");
    expect(approval).not.toBeInTheDocument();
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId: browserFlowId }));
  });

  it("polls through pending to verified success without caching the flow", async () => {
    const user = userEvent.setup();
    const store = storedAccountsState();
    const poll = vi.fn();
    const cancel = vi.fn();
    server.use(...store.handlers,
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl: browserUrl,
        intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", async ({ request }) => {
        poll(await request.json(), request.headers.get("Cache-Control"));
        if (poll.mock.calls.length === 1) return HttpResponse.json({ status: "pending" });
        const account = createProviderAccount({ provider: "cursor", email: "verified@example.org", accountKey: "fixture-id", sourceSetup: cursorSetup });
        store.add(account);
        return HttpResponse.json({ status: "success", result: {
          account,
          created: true, previousState: null,
          usage: cursorUsage,
        } });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", () => { cancel(); return HttpResponse.json({ status: "cancelled" }); }),
    );
    const { queryClient } = renderSection();
    seedModelQueries(queryClient);
    await selectCursor(user);
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    await screen.findByRole("link", { name: "Open Cursor" });
    expect(poll).not.toHaveBeenCalled();
    await waitFor(() => expect(poll).toHaveBeenCalledOnce(), { timeout: 3500 });
    expect(screen.getByText(/Waiting for approval/)).toBeVisible();
    await within(screen.getByRole("dialog")).findByText(/cursor\/fixture-model/, {}, { timeout: 3500 });
    expect(poll.mock.calls).toEqual([[{ flowId: browserFlowId }, "no-store"], [{ flowId: browserFlowId }, "no-store"]]);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("verified@example.org");
    expect(dialog).toHaveTextContent("cursor/fixture-fast");
    expect(dialog).toHaveTextContent(/Assigned model sources, search for src_cursor_subscription/);
    expect(dialog).not.toHaveTextContent("fixture-id");
    await expectModelQueriesInvalidated(queryClient);
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    await waitFor(() => expect(store.listRequests.length).toBeGreaterThan(1));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByTestId("provider-account-row")).toHaveTextContent("cursor/fixture-model");
    expect(cancel).not.toHaveBeenCalled();
  }, 12_000);

  it("cancels an active poll and discards its late result after explicit cancellation", async () => {
    const user = userEvent.setup();
    const poll = vi.fn();
    const cancel = vi.fn();
    let release!: () => void;
    const responseGate = new Promise<void>((resolve) => { release = resolve; });
    server.use(...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl: browserUrl,
        intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", async () => {
        poll();
        await responseGate;
        return HttpResponse.json({ error: { code: "cursor_login_failed", message: "late diagnostic" } }, { status: 502 });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", async ({ request }) => {
        cancel(await request.json());
        return HttpResponse.json({ status: "cancelled" });
      }),
    );
    renderSection();
    await selectCursor(user);
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    await screen.findByRole("link", { name: "Open Cursor" });
    try {
      await waitFor(() => expect(poll).toHaveBeenCalledOnce(), { timeout: 3500 });
      await user.click(screen.getByRole("button", { name: "Cancel sign-in" }));
      await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId: browserFlowId }));
    } finally {
      await act(async () => { release(); });
    }
    expect(screen.queryByRole("link", { name: "Open Cursor" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in to Cursor" })).toBeVisible();
  });

  it.each([
    browserUrl.replace("cursor.com", "example.org"),
    browserUrl.replace("cursor.com", "user@cursor.com"),
    `${browserUrl}&extra=test`,
    browserUrl.replace("redirectTarget=sdk", "redirectTarget=other"),
    browserUrl.replace("&uuid=", "&challenge="),
    browserUrl.replace("challenge=", "challenge=%0A"),
    browserUrl.replace("uuid=8", "uuid=invalid"),
    browserUrl.replace("challenge=B", "challenge="),
    `${browserUrl}&`,
    `${browserUrl}\n`,
  ])("fails closed and cancels an untrusted browser URL: %s", async (verificationUrl) => {
    const user = userEvent.setup();
    const cancel = vi.fn();
    const poll = vi.fn();
    server.use(...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl, intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", () => {
        poll();
        return HttpResponse.json({ error: { code: "cursor_login_failed" } }, { status: 502 });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", async ({ request }) => {
        cancel(await request.json());
        return HttpResponse.json({ status: "cancelled" });
      }),
    );
    renderSection();
    await selectCursor(user);
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    expect(await screen.findByText(/Could not sign in to Cursor/)).toBeVisible();
    expect(screen.queryByRole("link", { name: "Open Cursor" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).not.toHaveTextContent(verificationUrl);
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId: browserFlowId }));
    expect(poll).not.toHaveBeenCalled();
  });

  it("offers a new attempt after a flow expires", async () => {
    const user = userEvent.setup();
    server.use(...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl: browserUrl,
        intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", () => HttpResponse.json({
        error: { code: "cursor_flow_not_found", message: "private fixture diagnostic" },
      }, { status: 404 })),
    );
    renderSection();
    await selectCursor(user);
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    await screen.findByRole("link", { name: "Open Cursor" });
    expect(await screen.findByText(/The sign-in attempt ended or expired/, {}, { timeout: 3500 })).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry sign-in" })).toBeEnabled();
    expect(screen.queryByRole("link", { name: "Open Cursor" })).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("private fixture diagnostic");
  });

  it("offers personal-key import in Russian and explains safe Cursor failures", async () => {
    await i18n.changeLanguage("ru");
    const user = userEvent.setup();
    const codes = ["cursor_user_identity_required", "cursor_identity_conflict", "cursor_catalog_unavailable"];
    server.use(...storedAccountsState().handlers, http.post("/api/provider-accounts/cursor/onboard", () =>
      HttpResponse.json({ error: { code: codes.shift(), message: "private upstream text" } }, { status: 409 }),
    ));
    renderSection();
    await user.click(screen.getByRole("button", { name: "Добавить аккаунт провайдера" }));
    await user.click(screen.getByRole("combobox", { name: "Провайдер" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "По личному ключу" }));
    expect(dialog.querySelectorAll("input")).toHaveLength(1);
    expect(within(dialog).getByRole("link")).toHaveAttribute("href", "https://cursor.com/docs/sdk/typescript#authentication");
    const key = screen.getByLabelText("Личный API-ключ Cursor");
    await user.type(key, "test-key");
    const submit = screen.getByRole("button", { name: "Добавить аккаунт" });
    await user.click(submit);
    await screen.findByText(/личный ID/);
    expect(key).toHaveValue("test-key");
    await user.click(submit);
    await screen.findByText(/старая или конфликтующая запись/);
    await user.click(submit);
    expect(await within(dialog).findByText(/Не удалось получить каталог моделей Cursor/)).toHaveAttribute("role", "alert");
    expect(dialog).not.toHaveTextContent("private upstream text");
  });

  it.each(["manual", "browser"] as const)("shows the empty setup reason in the %s result and stored row", async (method) => {
    await i18n.changeLanguage("ru");
    const user = userEvent.setup();
    const store = storedAccountsState();
    const account = createProviderAccount({
      provider: "cursor", state: "active",
      sourceSetup: { status: "review_required", sourceId: null, models: [], lastSuccessAt: null },
    });
    const result = () => {
      store.add(account);
      return { account, created: true, usage: cursorUsage };
    };
    server.use(...store.handlers,
      http.post("/api/provider-accounts/cursor/onboard", () => HttpResponse.json(result())),
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl: browserUrl, intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", () => HttpResponse.json({ status: "success", result: result() })),
    );
    renderSection();
    await user.click(screen.getByTestId("provider-accounts-add"));
    await user.click(screen.getByRole("combobox", { name: "Провайдер" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    const dialog = within(screen.getByRole("dialog"));
    if (method === "manual") {
      await user.click(dialog.getByRole("button", { name: "По личному ключу" }));
      await user.type(dialog.getByLabelText("Личный API-ключ Cursor"), "fixture-key");
      await user.click(dialog.getByRole("button", { name: "Добавить аккаунт" }));
    } else {
      await user.click(dialog.getByRole("button", { name: "Войти в Cursor" }));
    }
    const reason = /нет доступных сопоставлений моделей Cursor/;
    expect(await dialog.findByText(reason, {}, { timeout: 3500 })).toBeVisible();
    expect(dialog.queryByText(/Назначенные источники моделей/)).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: i18n.t("common.actions.done") }));
    expect(await screen.findByTestId("provider-account-row")).toHaveTextContent(reason);
  });

  it("explains browser catalog failure without discarding the previous setup", async () => {
    await i18n.changeLanguage("ru");
    const user = userEvent.setup();
    const store = storedAccountsState([createProviderAccount({ provider: "cursor", sourceSetup: cursorSetup })]);
    server.use(...store.handlers,
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        flowId: browserFlowId, verificationUrl: browserUrl, intervalSeconds: 2, expiresInSeconds: 30,
      })),
      http.post("/api/provider-accounts/cursor/auth/poll", () => HttpResponse.json({
        error: { code: "cursor_catalog_unavailable", message: "private upstream text" },
      }, { status: 502 })),
      http.post("/api/provider-accounts/cursor/auth/cancel", () => HttpResponse.json({ status: "cancelled" })),
    );
    const { queryClient } = renderSection();
    seedModelQueries(queryClient);
    const row = await screen.findByTestId("provider-account-row");
    await user.click(screen.getByTestId("provider-accounts-add"));
    await user.click(screen.getByRole("combobox", { name: "Провайдер" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    await user.click(screen.getByRole("button", { name: "Войти в Cursor" }));
    const alert = await screen.findByRole("alert", {}, { timeout: 3500 });
    expect(alert).toHaveTextContent(/Не удалось получить каталог моделей Cursor/);
    expect(alert).not.toHaveTextContent("private upstream text");
    expect(row).toHaveTextContent("cursor/fixture-model");
    for (const key of cursorModelQueries) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);
  });

  it("shows distinct recovery guidance for unconfigured Cursor accounts", async () => {
    await i18n.changeLanguage("ru");
    const cases = [
      ["not_synced", "ещё не синхронизирован"],
      ["reauth_required", "требуется повторный вход"],
      ["source_disabled", "Источник моделей Cursor отключён"],
    ] as const;
    const store = storedAccountsState(cases.map(([status]) => createProviderAccount({
      provider: "cursor", accountKey: `fixture-${status}`,
      sourceSetup: { status, sourceId: null, models: [], lastSuccessAt: null },
    })));
    server.use(...store.handlers);
    renderSection();
    for (const [status, reason] of cases) {
      const cell = await screen.findByText(`fixture-${status}`);
      expect(cell.closest("tr")).toHaveTextContent(reason);
      expect(cell.closest("tr")).not.toHaveTextContent("Назначенные источники моделей");
    }
  });

  it("refreshes Cursor setup and dependent queries after pausing and deleting", async () => {
    const user = userEvent.setup();
    const account = createProviderAccount({ provider: "cursor", accountKey: "fixture-id", sourceSetup: cursorSetup });
    const store = storedAccountsState([account]);
    server.use(...store.handlers,
      http.post("/api/provider-accounts/cursor/fixture-id/state", async ({ request }) => {
        expect(await request.json()).toEqual({ state: "paused" });
        account.state = "paused";
        account.sourceSetup = { ...cursorSetup, status: "account_inactive", models: [] };
        return HttpResponse.json({ account: { ...account, sourceSetup: undefined }, changed: true, previousState: "active" });
      }),
    );
    const { queryClient } = renderSection();
    seedModelQueries(queryClient);
    const row = await screen.findByTestId("provider-account-row");
    expect(row).toHaveTextContent("cursor/fixture-model");
    await user.click(within(row).getByRole("button", { name: "Pause" }));
    expect(await within(row).findByText(/The Cursor account is inactive/)).toBeVisible();
    expect(row).not.toHaveTextContent("cursor/fixture-model");
    await expectModelQueriesInvalidated(queryClient);

    seedModelQueries(queryClient);
    await user.click(within(row).getByRole("button", { name: "Delete" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(row).not.toBeInTheDocument());
    await expectModelQueriesInvalidated(queryClient);
  });

  it("offers Grok and Cursor in the add dialog", async () => {
    const store = storedAccountsState();
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    await screen.findByText("No provider accounts yet");
    await user.click(screen.getByTestId("provider-accounts-add"));
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));

    expect((await screen.findAllByRole("option")).map((option) => option.textContent)).toEqual([
      "Grok", "Cursor",
    ]);
  });

  it("submits only Cursor credentials and shows safe billing facts", async () => {
    const user = userEvent.setup();
    const generic = vi.fn();
    const requests: unknown[] = [];
    const start = Date.UTC(2026, 0, 1);
    const end = Date.UTC(2026, 1, 1);
    const store = storedAccountsState();
    server.use(
      http.post("/api/provider-accounts/onboard", () => {
        generic();
        return new HttpResponse(null, { status: 500 });
      }),
      http.post("/api/provider-accounts/cursor/onboard", async ({ request }) => {
        requests.push(await request.json());
        const account = createProviderAccount({ provider: "cursor", accountKey: "cursor-user-23", email: "owner@example.org", sourceSetup: cursorSetup });
        store.add(account);
        return HttpResponse.json({
          account,
          created: true,
          previousState: null,
          usage: {
            billingCycleStartMs: start, billingCycleEndMs: end, enabled: false,
            planUsage: {
              totalSpend: 125, includedSpend: 125, bonusSpend: 0, remaining: 375, limit: 500,
              remainingBonus: false, autoPercentUsed: null, apiPercentUsed: null, totalPercentUsed: 25,
              message: "upstream text",
            },
            spendLimitUsage: null,
            raw: "upstream text",
          },
        });
      }),
      ...store.handlers,
    );
    const { queryClient: client } = renderSection();
    seedModelQueries(client);
    const key = await openCursorForm(user);
    expect(key).toHaveAttribute("type", "password");
    expect(screen.getByRole("dialog").querySelectorAll("input")).toHaveLength(1);
    await user.type(key, "  test-cursor-secret  ");
    await user.click(screen.getByRole("button", { name: "Add account" }));
    await screen.findByText("Usage tracking disabled");
    expect(client.getMutationCache().getAll().length).toBe(0);
    expect(requests).toEqual([{ apiKey: "test-cursor-secret" }]);
    expect(generic).not.toHaveBeenCalled();
    expect(store.listRequests.length).toBeGreaterThan(1);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("owner@example.org");
    expect(dialog).not.toHaveTextContent("cursor-user-23");
    expect(dialog).toHaveTextContent("Models confirmed in the catalog:");
    expect(dialog).toHaveTextContent("cursor/fixture-model, cursor/fixture-fast");
    expect(dialog).toHaveTextContent(/does not grant client key access or confirm a successful model request/);
    await expectModelQueriesInvalidated(client);
    expect(dialog).toHaveTextContent("$1.25");
    expect(dialog).toHaveTextContent("$3.75");
    expect(dialog).toHaveTextContent("25%");
    expect(dialog).toHaveTextContent(formatDateTimeInline(new Date(start).toISOString()));
    expect(dialog).toHaveTextContent(formatDateTimeInline(new Date(end).toISOString()));
    expect(dialog).not.toHaveTextContent("upstream text");
    expect(document.body).not.toHaveTextContent("test-cursor-secret");
    expect(screen.queryByLabelText("Cursor user API key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Done" }));
    const reopened = await openCursorForm(user);
    expect(reopened).toHaveValue("");
    expect(screen.queryByText("Usage tracking disabled")).not.toBeInTheDocument();
    await user.type(reopened, "another-test-key");
    await user.click(screen.getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Grok" }));
    await user.click(screen.getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    await user.click(screen.getByRole("button", { name: "With a personal key" }));
    expect(screen.getByLabelText("Cursor user API key")).toHaveValue("");
    expect(screen.queryByText("Usage tracking disabled")).not.toBeInTheDocument();
  });

  it("keeps a failed Cursor key masked for retry and clears it on close", async () => {
    const user = userEvent.setup();
    const retry = vi.fn();
    server.use(
      ...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/onboard", async ({ request }) => {
        retry(await request.json());
        return HttpResponse.json({ error: { code: "failed", message: "upstream test-cursor-secret" } }, { status: 502 });
      }),
    );
    renderSection();
    const key = await openCursorForm(user);
    await user.type(key, "test-cursor-secret");
    const submit = screen.getByRole("button", { name: "Add account" });
    await user.click(submit);
    await screen.findByText("Failed to add provider account");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveValue("test-cursor-secret");
    expect(document.body).not.toHaveTextContent("test-cursor-secret");
    await user.click(submit);
    await waitFor(() => expect(retry).toHaveBeenCalledTimes(2));
    expect(retry).toHaveBeenLastCalledWith({ apiKey: "test-cursor-secret" });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.keyboard("{Escape}");
    expect(await openCursorForm(user)).toHaveValue("");
    expect(screen.queryByText("Failed to add provider account")).not.toBeInTheDocument();
  });

  it("does not queue Cursor credentials while offline and clears them on close", async () => {
    const user = userEvent.setup();
    const post = vi.fn();
    server.use(
      ...storedAccountsState().handlers,
      http.post("/api/provider-accounts/cursor/onboard", () => {
        post();
        return HttpResponse.error();
      }),
    );
    const { queryClient } = renderSection();
    const key = await openCursorForm(user);
    await user.type(key, "test-cursor-secret");
    onlineManager.setOnline(false);
    await user.click(screen.getByRole("button", { name: "Add account" }));

    await screen.findByText("Failed to add provider account");
    expect(post).toHaveBeenCalledOnce();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    expect(await openCursorForm(user)).toHaveValue("");
  });

  it("displays legacy identities and states without offering any row actions", async () => {
    const legacy = [
      { provider: "cursor", state: "active", label: "Cursor", stateLabel: "Active" },
      { provider: "gemini", state: "reauth_required", label: "Gemini", stateLabel: "Re-auth required" },
      { provider: "antigravity", state: "paused", label: "Antigravity", stateLabel: "Paused" },
      { provider: "github_copilot", state: "active", label: "GitHub Copilot", stateLabel: "Active" },
      { provider: "unknown-provider", state: "historical-state", label: "unknown-provider", stateLabel: "historical-state" },
    ];
    const store = storedAccountsState(legacy.map(({ provider, state }) => createProviderAccount({
      provider,
      state,
      accountKey: "shared-legacy-key",
      displayName: `${provider} legacy identity`,
    })));
    server.use(...store.handlers);

    renderSection();
    const rows = await screen.findAllByRole("row");
    expect(rows).toHaveLength(legacy.length + 1);
    for (const { provider, label, stateLabel } of legacy) {
      const row = within(screen.getByRole("row", { name: new RegExp(`${provider} legacy identity`) }));
      expect(row.getByRole("cell", { name: label })).toBeInTheDocument();
      expect(row.getByRole("cell", { name: "shared-legacy-key" })).toBeInTheDocument();
      expect(row.getByText(stateLabel)).toBeInTheDocument();
      expect(row.queryAllByRole("button")).toHaveLength(0);
      expect(row.queryAllByRole("link")).toHaveLength(0);
      expect(row.queryByTestId("provider-account-reauth-hint")).not.toBeInTheDocument();
    }
  });

  it("does not fetch excluded activation programs when loading legacy Antigravity rows", async () => {
    const activationRequest = vi.fn();
    const store = storedAccountsState([createProviderAccount({ provider: "antigravity" })]);
    server.use(
      ...store.handlers,
      http.get("/api/provider-accounts/activations", () => {
        activationRequest();
        return HttpResponse.json({ activations: [] });
      }),
    );

    renderSection();
    expect(await screen.findByRole("cell", { name: "Antigravity" })).toBeInTheDocument();
    expect(activationRequest).not.toHaveBeenCalled();
  });
  it("renders a loading skeleton while the list request is pending", async () => {
    server.use(http.get("/api/provider-accounts", () => new Promise<Response>(() => {})));

    renderSection();

    expect(screen.getByRole("region", { name: "Provider accounts" })).toBeInTheDocument();
    expect(await screen.findByTestId("provider-accounts-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
  });

  it("renders the safe error envelope when the list request fails", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json(
          { error: { code: "provider_account_rejected", message: "Provider store unavailable" } },
          { status: 500 },
        ),
      ),
    );

    renderSection();

    expect(await screen.findByText("Provider store unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
    expect(screen.queryByText("No provider accounts yet")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  it("renders the empty state when no provider accounts are stored", async () => {
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })));

    renderSection();

    expect(await screen.findByText("No provider accounts yet")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-table-wrapper")).not.toBeInTheDocument();
  });

  it("lists identity, metadata, lifecycle state and timestamps without token values", async () => {
    const store = storedAccountsState([
      createProviderAccount({
        provider: "gemini",
        accountKey: "gemini-acct-1",
        displayName: "Gemini primary",
        email: "gemini@example.com",
        state: "reauth_required",
      }),
    ]);
    server.use(...store.handlers);

    renderSection();

    expect(await screen.findByTestId("provider-account-row")).toBeInTheDocument();
    expect(screen.getByText("Gemini")).toBeInTheDocument();
    expect(screen.getByText("Gemini primary")).toBeInTheDocument();
    expect(screen.getByText("gemini@example.com")).toBeInTheDocument();
    expect(screen.getByText("gemini-acct-1")).toBeInTheDocument();
    expect(screen.getByText("Re-auth required")).toBeInTheDocument();
    const row = screen.getByTestId("provider-account-row");
    expect(row.textContent).toContain("2025");
    expect(row.textContent).toContain("2026");
    expect(row.textContent).not.toMatch(/token/i);
  });

  it.each(["Grok", "Cursor"])("copies the full %s reference and hides its prefix and copy control on permission loss", async (label) => {
    const provider = label.toLowerCase();
    const providerAccountRef = "a1b2c3d4e5f60718293a4b5c6d7e8f90";
    const accounts = [
      { ...createProviderAccount({ provider, accountKey: `${provider}-1` }), providerAccountRef },
      { ...createProviderAccount({ provider: "gemini", accountKey: "gemini-1" }), providerAccountRef },
      createProviderAccount({ provider: "grok", accountKey: "legacy-grok" }),
    ];
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts })));
    const user = userEvent.setup();
    vi.stubGlobal("isSecureContext", true);
    try {
      const { container } = renderSection();
      const prefix = await screen.findByText("a1b2c3d4…");
      expect(prefix.closest("tr")).toHaveTextContent(`${provider}-1`);
      await user.click(screen.getByRole("button", { name: `Copy ${label} account ID` }));
      expect(await navigator.clipboard.readText()).toBe(providerAccountRef);

      for (const permission of ["accounts:write", "conversations:read"]) {
        act(() => useAuthStore.setState({
          permissions: ADMIN_PERMISSIONS.filter((grant) => !grant.startsWith(`${permission}:`)),
        }));
        expect(screen.queryByText("a1b2c3d4…")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: `Copy ${label} account ID` })).not.toBeInTheDocument();
        expect(container.innerHTML).not.toContain(providerAccountRef);
        if (permission === "accounts:write") expect(screen.getByText(`${provider}-1`)).toBeInTheDocument();
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("opens the selected Cursor flow without starting sign-in", async () => {
    const start = vi.fn();
    server.use(...storedAccountsState().handlers, http.post("/api/provider-accounts/cursor/auth/start", () => {
      start();
      return new HttpResponse(null, { status: 500 });
    }));
    const user = userEvent.setup();
    const client = new QueryClient();
    render(<QueryClientProvider client={client}><ProviderAccountsSection provider="cursor" /></QueryClientProvider>);
    await screen.findByText("No saved accounts for Cursor");
    expect(screen.queryByTestId("provider-accounts-grok-device")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("provider-accounts-add"));
    expect(within(screen.getByRole("dialog")).getByRole("combobox")).toHaveTextContent("Cursor");
    expect(start).not.toHaveBeenCalled();
  });

  it("filters the shared inventory locally and retains the scoped API for other callers", async () => {
    const store = storedAccountsState([
      createProviderAccount({ provider: "grok", accountKey: "grok-acct-1" }),
      createProviderAccount({ provider: "gemini", accountKey: "gemini-acct-1" }),
    ]);
    server.use(...store.handlers);
    const client = new QueryClient();
    render(<QueryClientProvider client={client}><ProviderAccountsSection provider="gemini" /></QueryClientProvider>);
    expect(await screen.findByText("gemini-acct-1")).toBeVisible();
    expect(screen.queryByText("grok-acct-1")).not.toBeInTheDocument();
    expect(store.listRequests).toEqual([null]);
    expect((await listProviderAccounts("gemini")).accounts.map((row) => row.accountKey)).toEqual(["gemini-acct-1"]);
    expect(store.listRequests.at(-1)).toBe("gemini");
  });

  it("adds an account, submits credentials once, and clears token inputs", async () => {
    const store = storedAccountsState([]);
    const onboardBodies: Record<string, unknown>[] = [];
    const cursor = vi.fn();
    server.use(
      http.post("/api/provider-accounts/cursor/onboard", () => {
        cursor();
        return new HttpResponse(null, { status: 500 });
      }),
      http.post("/api/provider-accounts/onboard", async ({ request }) => {
        onboardBodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({
          account: createProviderAccount({ provider: "grok", accountKey: "new-acct" }),
          created: true,
          previousState: null,
        });
      }),
      ...store.handlers,
    );
    const user = userEvent.setup();

    renderSection();
    await user.type(await openCursorForm(user), "test-cursor-secret");
    await user.click(screen.getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Grok" }));
    expect(screen.queryByLabelText("Cursor user API key")).not.toBeInTheDocument();
    await user.type(await screen.findByLabelText("Account key"), "new-acct");
    await user.type(screen.getByLabelText("Access token"), "sk-test-access-value");
    await user.type(screen.getByLabelText("Refresh token"), "rt-test-refresh-value");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(onboardBodies).toHaveLength(1);
    expect(cursor).not.toHaveBeenCalled();
    expect(onboardBodies[0]).toEqual({
      provider: "grok",
      accountKey: "new-acct",
      accessToken: "sk-test-access-value",
      refreshToken: "rt-test-refresh-value",
    });
    await user.click(screen.getByTestId("provider-accounts-add"));
    expect(await screen.findByLabelText("Access token")).toHaveValue("");
    expect(screen.getByLabelText("Refresh token")).toHaveValue("");
    expect(screen.queryByText("sk-test-access-value")).not.toBeInTheDocument();
    expect(screen.queryByText("rt-test-refresh-value")).not.toBeInTheDocument();
  });

  it("keeps the dialog open and shows refusal without echoing tokens", async () => {
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/provider-accounts/onboard", () =>
        HttpResponse.json(
          { error: { code: "duplicate_provider_identity", message: "Duplicate provider identity" } },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();

    renderSection();
    await user.click(await screen.findByTestId("provider-accounts-add"));
    await user.type(await screen.findByLabelText("Account key"), "dup-acct");
    await user.type(screen.getByLabelText("Access token"), "sk-duplicate-value");
    await user.type(screen.getByLabelText("Refresh token"), "rt-duplicate-value");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    expect(await screen.findByText("Duplicate provider identity")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByLabelText("Access token")).toHaveValue("sk-duplicate-value");
    expect(screen.queryByText("sk-duplicate-value")).not.toBeInTheDocument();
  });

  it("keeps every token input write-only", async () => {
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })));
    const user = userEvent.setup();

    renderSection();
    await user.click(await screen.findByTestId("provider-accounts-add"));

    expect(screen.getByLabelText("Access token")).toHaveAttribute("type", "password");
    expect(screen.getByLabelText("Refresh token")).toHaveAttribute("type", "password");
    expect(screen.getByLabelText("ID token (optional)")).toHaveAttribute("type", "password");
  });

  it("deletes an account only after explicit confirmation naming the pair", async () => {
    const store = storedAccountsState([createProviderAccount({})]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    await user.click(within(row).getByRole("button", { name: "Delete" }));

    const confirmDialog = screen.getByRole("alertdialog");
    expect(confirmDialog.textContent).toContain("grok / grok-acct-1");
    await user.click(within(confirmDialog).getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument());
    expect(store.accounts).toHaveLength(0);
  });

  it("hides the section from principals without dashboard admin access", () => {
    useAuthStore.setState({ permissions: OPERATOR_PERMISSIONS });

    renderSection();

    expect(screen.queryByTestId("provider-accounts-section")).not.toBeInTheDocument();
  });

  it("renders read-only for admin access without write access", async () => {
    useAuthStore.setState({ permissions: READ_ONLY_PERMISSIONS });
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount()] })));

    renderSection();

    expect(await screen.findByTestId("provider-account-row")).toBeInTheDocument();
    expect(screen.getByTestId("provider-accounts-add")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
  });

  it("stacks the toolbar and scrolls the table on narrow viewports", async () => {
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount()] })));

    renderSection();

    expect(await screen.findByTestId("provider-account-row")).toBeInTheDocument();
    expect(screen.getByTestId("provider-accounts-toolbar")).toHaveClass("flex-col", "sm:flex-row", "sm:flex-wrap");
    expect(screen.getByTestId("provider-accounts-table-wrapper")).toHaveClass("overflow-x-auto");
    expect(screen.getByTestId("provider-accounts-section")).toHaveClass("sm:p-4");
  });
});
