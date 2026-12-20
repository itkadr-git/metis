import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import type { ProviderActivation } from "@/features/provider-accounts/schemas";

const ACTIVATIONS_PATH = "/api/provider-accounts/activations";

function activation(overrides: Partial<ProviderActivation> = {}): ProviderActivation {
  return {
    provider: "antigravity",
    accountKey: "antigravity-acct-1",
    program: "antigravity_promo",
    state: "activated",
    createdAt: "2026-01-02T03:04:05Z",
    updatedAt: "2026-01-02T03:04:05Z",
    ...overrides,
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

describe("ProviderAccountsSection Antigravity activation states", () => {
  it("renders both activation badges independently of the lifecycle badge", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [
            createProviderAccount({
              provider: "antigravity",
              accountKey: "antigravity-acct-1",
              state: "paused",
            }),
          ],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () =>
        HttpResponse.json({
          activations: [
            activation({ program: "antigravity_promo", state: "activated" }),
            activation({ program: "antigravity_account_activation", state: "pending" }),
          ],
        }),
      ),
    );

    renderSection();
    const row = await screen.findByTestId("provider-account-row");

    expect(within(row).getByText("Paused")).toBeInTheDocument();
    expect(
      within(row).getByTestId("provider-account-activation-antigravity_promo"),
    ).toHaveTextContent("Promo: Activated");
    expect(
      within(row).getByTestId("provider-account-activation-antigravity_account_activation"),
    ).toHaveTextContent("Account activation: Pending");
    expect(screen.queryByTestId("provider-accounts-activations-error")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-activations-loading")).not.toBeInTheDocument();
  });

  it("groups activation records per provider and accountKey without cross-talk", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [
            createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-1" }),
            createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-2" }),
          ],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () =>
        HttpResponse.json({
          activations: [
            activation({ accountKey: "antigravity-acct-1", state: "activated" }),
            activation({ accountKey: "antigravity-acct-2", state: "revoked" }),
            activation({ accountKey: "antigravity-acct-3", state: "pending" }),
          ],
        }),
      ),
    );

    renderSection();
    const rows = await screen.findAllByTestId("provider-account-row");
    expect(rows).toHaveLength(2);

    expect(
      within(rows[0]!).getByTestId("provider-account-activation-antigravity_promo"),
    ).toHaveTextContent("Promo: Activated");
    expect(
      within(rows[1]!).getByTestId("provider-account-activation-antigravity_promo"),
    ).toHaveTextContent("Promo: Revoked");
    expect(screen.getAllByTestId("provider-account-activation-antigravity_promo")).toHaveLength(2);
    expect(screen.queryByText("Pending")).not.toBeInTheDocument();
  });

  it("renders no Antigravity activation badges on other providers' rows", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [createProviderAccount({ provider: "gemini", accountKey: "gemini-acct-1" })],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () =>
        HttpResponse.json({
          activations: [
            activation({ provider: "gemini", accountKey: "gemini-acct-1", state: "activated" }),
          ],
        }),
      ),
    );

    renderSection();
    const row = await screen.findByTestId("provider-account-row");

    expect(within(row).getByText("Active")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-account-activations")).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("provider-account-activation-antigravity_promo"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("provider-account-activation-antigravity_account_activation"),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-activations-error")).not.toBeInTheDocument();
  });

  it("shows a separate warning and keeps the list when the activations request fails", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [createProviderAccount({ provider: "antigravity" })],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () =>
        HttpResponse.json(
          { error: { code: "provider_account_rejected", message: "Provider store unavailable" } },
          { status: 500 },
        ),
      ),
    );

    renderSection();
    const row = await screen.findByTestId("provider-account-row");

    const warning = screen.getByTestId("provider-accounts-activations-error");
    expect(warning).toHaveTextContent(
      "Antigravity activation states are unavailable right now. The account list is unaffected.",
    );
    expect(warning.textContent).not.toContain("500");
    expect(warning.textContent).not.toContain("Provider store unavailable");
    expect(within(row).getByText("Active")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-activations-loading")).not.toBeInTheDocument();
  });

  it("shows a loading strip without hiding rows while activations are pending", async () => {
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [createProviderAccount({ provider: "antigravity" })],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () => new Promise<Response>(() => {})),
    );

    renderSection();
    const row = await screen.findByTestId("provider-account-row");

    expect(screen.getByTestId("provider-accounts-activations-loading")).toBeInTheDocument();
    expect(within(row).getByText("Active")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-activations-error")).not.toBeInTheDocument();
  });

  it("refetches activations through the shared provider-accounts invalidation after a mutation", async () => {
    const account = createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-1", state: "active" });
    let activationRequests = 0;
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({ accounts: [account] }),
      ),
      http.get(ACTIVATIONS_PATH, () => {
        activationRequests += 1;
        return HttpResponse.json({
          activations: [
            activation({ state: activationRequests === 1 ? "pending" : "activated" }),
          ],
        });
      }),
      http.post("/api/provider-accounts/:provider/:accountKey/state", async ({ request }) => {
        const body = (await request.json()) as { state: string };
        account.state = body.state as typeof account.state;
        return HttpResponse.json({ account, previousState: "active", changed: true });
      }),
    );
    const user = userEvent.setup();

    renderSection();
    const row = await screen.findByTestId("provider-account-row");
    const promoBadge = await within(row).findByTestId(
      "provider-account-activation-antigravity_promo",
      {},
      { timeout: 5000 },
    );
    expect(promoBadge).toHaveTextContent("Promo: Pending");

    await user.click(within(row).getByRole("button", { name: "Pause" }));

    await waitFor(
      () =>
        expect(
          within(row).getByTestId("provider-account-activation-antigravity_promo"),
        ).toHaveTextContent("Promo: Activated"),
      { timeout: 5000 },
    );
    await waitFor(() => expect(within(row).getByText("Paused")).toBeInTheDocument(), {
      timeout: 5000,
    });
    expect(activationRequests).toBe(2);
  });
});
