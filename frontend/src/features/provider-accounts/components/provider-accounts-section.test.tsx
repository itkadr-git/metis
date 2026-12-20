import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  ADMIN_PERMISSIONS,
  OPERATOR_PERMISSIONS,
  createProviderAccount,
} from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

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
  return render(
    <QueryClientProvider client={queryClient}>
      <ProviderAccountsSection />
    </QueryClientProvider>,
  );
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

afterEach(() => {
  server.resetHandlers();
});

describe("ProviderAccountsSection", () => {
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
    server.use(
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
    await user.click(await screen.findByTestId("provider-accounts-add"));
    await user.type(await screen.findByLabelText("Account key"), "new-acct");
    await user.type(screen.getByLabelText("Access token"), "sk-test-access-value");
    await user.type(screen.getByLabelText("Refresh token"), "rt-test-refresh-value");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(onboardBodies).toHaveLength(1);
    expect(onboardBodies[0]).toMatchObject({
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
    expect(screen.getByTestId("provider-accounts-toolbar")).toHaveClass("flex-col", "sm:flex-row");
    expect(screen.getByTestId("provider-accounts-table-wrapper")).toHaveClass("overflow-x-auto");
    expect(screen.getByTestId("provider-accounts-section")).toHaveClass("sm:p-4");
  });
});
