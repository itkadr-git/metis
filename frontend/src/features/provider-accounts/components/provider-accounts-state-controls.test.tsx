import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const READ_ONLY_PERMISSIONS = ["read", "accounts:read:all", "conversations:read:all", "dashboard:read:all"];

type StoredAccount = ReturnType<typeof createProviderAccount>;

type StateRequest = { provider: string; accountKey: string; state: string };

/** Mirror of `states.ACCOUNT_STATE_TRANSITIONS` for the fake store route. */
const DECLARED_TRANSITIONS: Record<string, readonly string[]> = {
  active: ["paused", "reauth_required", "banned", "retired"],
  paused: ["active", "banned", "retired"],
  reauth_required: ["active", "paused", "banned", "retired"],
  banned: ["retired"],
  retired: [],
};

function storedAccountsState(initial: StoredAccount[] = []) {
  const accounts = [...initial];
  const stateRequests: StateRequest[] = [];
  let refusalMessage: string | null = null;
  return {
    get accounts() {
      return accounts;
    },
    get stateRequests() {
      return stateRequests;
    },
    refuseNextStateRequest(message: string) {
      refusalMessage = message;
    },
    handlers: [
      http.get("/api/provider-accounts", ({ request }) => {
        const provider = new URL(request.url).searchParams.get("provider");
        return HttpResponse.json({
          accounts: provider ? accounts.filter((a) => a.provider === provider) : accounts,
        });
      }),
      http.post("/api/provider-accounts/:provider/:accountKey/state", async ({ request, params }) => {
        const { provider, accountKey } = params as { provider: string; accountKey: string };
        const body = (await request.json()) as { state: string };
        stateRequests.push({ provider, accountKey, state: body.state });
        if (refusalMessage) {
          const message = refusalMessage;
          refusalMessage = null;
          return HttpResponse.json(
            { error: { code: "provider_state_transition_invalid", message } },
            { status: 409 },
          );
        }
        const account = accounts.find((a) => a.provider === provider && a.accountKey === accountKey);
        if (!account) {
          return HttpResponse.json(
            { error: { code: "provider_account_not_found", message: "Provider account not found" } },
            { status: 404 },
          );
        }
        const previousState = account.state;
        if (!(DECLARED_TRANSITIONS[previousState] ?? []).includes(body.state)) {
          return HttpResponse.json(
            {
              error: {
                code: "provider_state_transition_invalid",
                message: `Provider account state transition from ${previousState} to ${body.state} is not declared`,
              },
            },
            { status: 409 },
          );
        }
        account.state = body.state;
        return HttpResponse.json({ account, previousState, changed: previousState !== body.state });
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

describe("ProviderAccountsSection lifecycle state controls", () => {
  it("pauses an active account through the state route and reflects the new state", async () => {
    const store = storedAccountsState([createProviderAccount({ state: "active" })]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    expect(within(row).getByRole("button", { name: "Pause" })).toBeEnabled();
    await user.click(within(row).getByRole("button", { name: "Pause" }));

    await waitFor(() => expect(within(row).getByText("Paused")).toBeInTheDocument());
    expect(within(row).queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(store.stateRequests).toEqual([
      { provider: "grok", accountKey: "grok-acct-1", state: "paused" },
    ]);
  });

  it("resumes a paused account back to active", async () => {
    const store = storedAccountsState([createProviderAccount({ state: "paused" })]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    await user.click(within(row).getByRole("button", { name: "Resume" }));

    await waitFor(() => expect(within(row).getByText("Active")).toBeInTheDocument());
    expect(store.stateRequests).toEqual([
      { provider: "grok", accountKey: "grok-acct-1", state: "active" },
    ]);
  });

  it("shows a safe re-auth hint and still allows resume from reauth_required", async () => {
    const store = storedAccountsState([createProviderAccount({ state: "reauth_required" })]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    expect(screen.getByTestId("provider-account-reauth-hint")).toHaveTextContent(
      "Re-authentication is required",
    );
    await user.click(within(row).getByRole("button", { name: "Resume" }));

    await waitFor(() => expect(within(row).getByText("Active")).toBeInTheDocument());
    expect(screen.queryByTestId("provider-account-reauth-hint")).not.toBeInTheDocument();
    expect(store.stateRequests).toEqual([
      { provider: "grok", accountKey: "grok-acct-1", state: "active" },
    ]);
  });

  it("keeps the row state and renders the safe refusal envelope on an invalid transition", async () => {
    const store = storedAccountsState([createProviderAccount({ state: "active" })]);
    server.use(...store.handlers);
    // The stored row moved server-side while the dashboard still renders the
    // stale `active` badge, so the backend answers the safe 409 envelope.
    store.refuseNextStateRequest(
      "Provider account state transition from banned to paused is not declared",
    );
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    await user.click(within(row).getByRole("button", { name: "Pause" }));

    expect(
      await screen.findByText(
        "Provider account state transition from banned to paused is not declared",
      ),
    ).toBeInTheDocument();
    expect(within(row).getByText("Active")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Pause" })).toBeEnabled();
    expect(store.stateRequests).toEqual([
      { provider: "grok", accountKey: "grok-acct-1", state: "paused" },
    ]);
  });

  it("disables only the busy row's controls while its own transition is in flight", async () => {
    const store = storedAccountsState([
      createProviderAccount({ accountKey: "acct-a", state: "active" }),
      createProviderAccount({ accountKey: "acct-b", state: "paused" }),
    ]);
    server.use(...store.handlers);
    const gate: { promise: Promise<void>; release: () => void } = {
      promise: Promise.resolve(),
      release: () => {},
    };
    gate.promise = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    server.use(
      http.post("/api/provider-accounts/:provider/:accountKey/state", async () => {
        await gate.promise;
        return HttpResponse.json({
          account: store.accounts[0],
          previousState: "active",
          changed: true,
        });
      }),
    );
    const user = userEvent.setup();

    renderSection();
    const rows = await screen.findAllByTestId("provider-account-row");
    const activeRow = rows[0]!;
    const pausedRow = rows[1]!;
    await user.click(within(activeRow).getByRole("button", { name: "Pause" }));

    await waitFor(() =>
      expect(within(activeRow).getByRole("button", { name: "Pause" })).toBeDisabled(),
    );
    expect(within(activeRow).getByRole("button", { name: "Delete" })).toBeEnabled();
    expect(within(pausedRow).getByRole("button", { name: "Resume" })).toBeEnabled();

    gate.release();
    await waitFor(() =>
      expect(within(activeRow).getByRole("button", { name: "Pause" })).toBeEnabled(),
    );
    expect(within(pausedRow).getByRole("button", { name: "Resume" })).toBeEnabled();
  });

  it("renders read-only lifecycle controls without dashboard write access", async () => {
    useAuthStore.setState({ permissions: READ_ONLY_PERMISSIONS });
    const store = storedAccountsState([
      createProviderAccount({ accountKey: "acct-a", state: "active" }),
      createProviderAccount({ accountKey: "acct-b", state: "paused" }),
    ]);
    server.use(...store.handlers);
    const user = userEvent.setup();

    renderSection();
    const rows = await screen.findAllByTestId("provider-account-row");
    await user.click(within(rows[0]!).getByRole("button", { name: "Pause" }));
    await user.click(within(rows[1]!).getByRole("button", { name: "Resume" }));

    expect(within(rows[0]!).getByRole("button", { name: "Pause" })).toBeDisabled();
    expect(within(rows[1]!).getByRole("button", { name: "Resume" })).toBeDisabled();
    expect(within(rows[0]!).getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(store.stateRequests).toEqual([]);
  });

  it("offers no recovery controls for banned or retired accounts", async () => {
    const store = storedAccountsState([
      createProviderAccount({ accountKey: "acct-banned", state: "banned" }),
      createProviderAccount({ accountKey: "acct-retired", state: "retired" }),
    ]);
    server.use(...store.handlers);

    renderSection();
    const rows = await screen.findAllByTestId("provider-account-row");

    for (const row of rows) {
      expect(within(row).queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
      expect(within(row).queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
      expect(within(row).getByRole("button", { name: "Delete" })).toBeInTheDocument();
    }
    expect(screen.queryByTestId("provider-account-reauth-hint")).not.toBeInTheDocument();
    expect(screen.getByText("Banned")).toBeInTheDocument();
    expect(screen.getByText("Retired")).toBeInTheDocument();
  });
});
