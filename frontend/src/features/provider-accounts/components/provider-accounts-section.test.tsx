import { QueryClient, QueryClientProvider, onlineManager } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import i18n from "@/i18n";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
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
        return HttpResponse.json({ status: "success", result: {
          account: createProviderAccount({ provider: "cursor", email: "verified@example.org", accountKey: "fixture-id" }),
          created: true, previousState: null,
          usage: { billingCycleStartMs: null, billingCycleEndMs: null, enabled: true, spendLimitUsage: null,
            planUsage: { totalSpend: null, includedSpend: null, bonusSpend: null, remaining: null, limit: null,
              remainingBonus: null, autoPercentUsed: null, apiPercentUsed: null, totalPercentUsed: null } },
        } });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", () => { cancel(); return HttpResponse.json({ status: "cancelled" }); }),
    );
    const { queryClient } = renderSection();
    await selectCursor(user);
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    await screen.findByRole("link", { name: "Open Cursor" });
    expect(poll).not.toHaveBeenCalled();
    await waitFor(() => expect(poll).toHaveBeenCalledOnce(), { timeout: 3500 });
    expect(screen.getByText(/Waiting for approval/)).toBeVisible();
    await screen.findByText("verified@example.org", {}, { timeout: 3500 });
    expect(poll.mock.calls).toEqual([[{ flowId: browserFlowId }, "no-store"], [{ flowId: browserFlowId }, "no-store"]]);
    expect(screen.getByRole("dialog")).not.toHaveTextContent("fixture-id");
    expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
    await waitFor(() => expect(store.listRequests.length).toBeGreaterThan(1));
    await user.click(screen.getByRole("button", { name: "Done" }));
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
    const codes = ["cursor_user_identity_required", "cursor_identity_conflict"];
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
    expect(dialog).not.toHaveTextContent("private upstream text");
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
        return HttpResponse.json({
          account: createProviderAccount({ provider: "cursor", accountKey: "cursor-user-23", email: "owner@example.org" }),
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
    expect(dialog).toHaveTextContent(/model access/i);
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

  it("copies the full Grok reference and hides its prefix and copy control on permission loss", async () => {
    const providerAccountRef = "a1b2c3d4e5f60718293a4b5c6d7e8f90";
    const accounts = [
      { ...createProviderAccount({ provider: "grok", accountKey: "grok-1" }), providerAccountRef },
      { ...createProviderAccount({ provider: "gemini", accountKey: "gemini-1" }), providerAccountRef },
      createProviderAccount({ provider: "grok", accountKey: "legacy-grok" }),
    ];
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({ accounts })));
    const user = userEvent.setup();
    vi.stubGlobal("isSecureContext", true);
    try {
      const { container } = renderSection();
      const prefix = await screen.findByText("a1b2c3d4…");
      expect(prefix.closest("tr")).toHaveTextContent("grok-1");
      await user.click(screen.getByRole("button", { name: "Copy Grok account ID" }));
      expect(await navigator.clipboard.readText()).toBe(providerAccountRef);

      for (const permission of ["accounts:write", "conversations:read"]) {
        act(() => useAuthStore.setState({
          permissions: ADMIN_PERMISSIONS.filter((grant) => !grant.startsWith(`${permission}:`)),
        }));
        expect(screen.queryByText("a1b2c3d4…")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Copy Grok account ID" })).not.toBeInTheDocument();
        expect(container.innerHTML).not.toContain(providerAccountRef);
        if (permission === "accounts:write") expect(screen.getByText("grok-1")).toBeInTheDocument();
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("narrows the listing through the provider filter query param", async () => {
    const store = storedAccountsState([
      createProviderAccount({ provider: "grok", accountKey: "grok-acct-1" }),
      createProviderAccount({ provider: "gemini", accountKey: "gemini-acct-1" }),
    ]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();

    await screen.findByText("grok-acct-1");
    await user.click(screen.getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Gemini" }));

    await waitFor(() => expect(screen.getAllByTestId("provider-account-row")).toHaveLength(1));
    expect(screen.getByText("gemini-acct-1")).toBeInTheDocument();
    expect(screen.queryByText("grok-acct-1")).not.toBeInTheDocument();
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
