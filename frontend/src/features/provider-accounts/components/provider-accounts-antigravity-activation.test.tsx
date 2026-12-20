import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import type { ProviderActivation } from "@/features/provider-accounts/schemas";

const toastSuccess = vi.fn();
const toastWarning = vi.fn();
const toastError = vi.fn();

vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    warning: (...args: unknown[]) => toastWarning(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}));

const ACTIVATIONS_PATH = "/api/provider-accounts/activations";
const ACTIVATION_PATH = "/api/provider-accounts/antigravity/activation/:accountKey";
const READ_ONLY_PERMISSIONS = ["read", "accounts:read:all", "conversations:read:all", "dashboard:read:all"];

function activation(overrides: Partial<ProviderActivation> = {}): ProviderActivation {
  return {
    provider: "antigravity",
    accountKey: "antigravity-acct-1",
    program: "antigravity_account_activation",
    state: "not_activated",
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

function antigravityHandlers(options: {
  accountActivationState?: ProviderActivation["state"];
  activationResponse?: Record<string, unknown>;
  activationStatus?: number;
} = {}) {
  const state = {
    activationRequests: [] as string[],
    activationListRequests: 0,
    accountActivationState: options.accountActivationState ?? "not_activated",
  };
  const handlers = [
    http.get("/api/provider-accounts", () =>
      HttpResponse.json({
        accounts: [
          createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-1" }),
          createProviderAccount({ provider: "gemini", accountKey: "gemini-acct-1" }),
        ],
      }),
    ),
    http.get(ACTIVATIONS_PATH, () => {
      state.activationListRequests += 1;
      return HttpResponse.json({
        activations: [
          activation({ state: state.accountActivationState }),
        ],
      });
    }),
    http.post(ACTIVATION_PATH, ({ params }) => {
      const { accountKey } = params as { accountKey: string };
      state.activationRequests.push(accountKey);
      if (options.activationStatus != null) {
        return HttpResponse.json(
          {
            error: {
              code: "provider_account_rejected",
              message: "Activation store unavailable",
            },
          },
          { status: options.activationStatus },
        );
      }
      const next = options.activationResponse ?? { outcome: "activated", changed: true };
      if (next.outcome === "activated") {
        state.accountActivationState = "activated";
      } else if (next.outcome === "pending") {
        state.accountActivationState = "pending";
      }
      return HttpResponse.json({
        denialReason: null,
        catalogModelCount: 7,
        ...next,
      });
    }),
  ];
  return { state, handlers };
}

beforeEach(() => {
  toastSuccess.mockClear();
  toastWarning.mockClear();
  toastError.mockClear();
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

describe("ProviderAccountsSection Antigravity account activation action", () => {
  it("activates on the operator click, toasts success and refreshes the activation badge", async () => {
    const { state, handlers } = antigravityHandlers();
    server.use(...handlers);
    const user = userEvent.setup();

    renderSection();
    const row = (await screen.findAllByTestId("provider-account-row"))[0]!;
    const badge = await within(row).findByTestId(
      "provider-account-activation-antigravity_account_activation",
    );
    expect(badge).toHaveTextContent("Account activation: Not activated");
    expect(state.activationRequests).toEqual([]);

    await user.click(within(row).getByTestId("provider-account-activate-antigravity"));

    await waitFor(() =>
      expect(
        within(row).getByTestId("provider-account-activation-antigravity_account_activation"),
      ).toHaveTextContent("Account activation: Activated"),
    );
    expect(state.activationRequests).toEqual(["antigravity-acct-1"]);
    expect(toastSuccess).toHaveBeenCalledWith("Antigravity account activated");
    expect(toastWarning).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
    // Busy-per-row: the settled action is clickable again.
    await waitFor(() =>
      expect(within(row).getByTestId("provider-account-activate-antigravity")).toBeEnabled(),
    );
  });

  it("treats already_activated as the idempotent success", async () => {
    const { state, handlers } = antigravityHandlers({
      activationResponse: { outcome: "already_activated", changed: false },
    });
    server.use(...handlers);
    const user = userEvent.setup();

    renderSection();
    const row = (await screen.findAllByTestId("provider-account-row"))[0]!;
    await user.click(within(row).getByTestId("provider-account-activate-antigravity"));

    await waitFor(() => expect(toastSuccess).toHaveBeenCalled());
    expect(toastSuccess).toHaveBeenCalledWith("Antigravity account was already activated");
    expect(toastWarning).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
    expect(state.activationRequests).toEqual(["antigravity-acct-1"]);
  });

  it("presents typed pending and refusal outcomes as warnings, never as success", async () => {
    const EXPECTED_WARNING: Record<string, string> = {
      pending: "Activation is still pending upstream; check the activation badges again later.",
      eligibility_refused: "Upstream eligibility was not proven, so the account stays unactivated.",
      probe_failed: "The upstream eligibility check failed, so the account stays unactivated.",
    };
    for (const [outcome, expectedWarning] of Object.entries(EXPECTED_WARNING)) {
      toastWarning.mockClear();
      toastSuccess.mockClear();
      const { handlers } = antigravityHandlers({ activationResponse: { outcome, changed: false } });
      server.use(...handlers);
      const user = userEvent.setup();

      renderSection();
      const row = (await screen.findAllByTestId("provider-account-row"))[0]!;
      await user.click(within(row).getByTestId("provider-account-activate-antigravity"));

      await waitFor(() => expect(toastWarning).toHaveBeenCalledTimes(1));
      expect(toastWarning).toHaveBeenCalledWith(expectedWarning);
      expect(toastSuccess).not.toHaveBeenCalled();
      expect(toastError).not.toHaveBeenCalled();
      // The action re-enables after a typed non-success so the operator can retry.
      await waitFor(() =>
        expect(within(row).getByTestId("provider-account-activate-antigravity")).toBeEnabled(),
      );
      server.resetHandlers();
    }
  });

  it("keeps the activation and promo actions write-gated and absent on other providers", async () => {
    useAuthStore.setState({ permissions: READ_ONLY_PERMISSIONS, canWrite: false });
    const { state, handlers } = antigravityHandlers();
    server.use(...handlers);

    renderSection();
    const rows = await screen.findAllByTestId("provider-account-row");

    expect(within(rows[0]!).getByTestId("provider-account-activate-antigravity")).toBeDisabled();
    expect(within(rows[0]!).getByTestId("provider-account-promo-action")).toBeDisabled();
    expect(within(rows[1]!).queryByTestId("provider-account-activate-antigravity")).not.toBeInTheDocument();
    expect(within(rows[1]!).queryByTestId("provider-account-promo-action")).not.toBeInTheDocument();
    expect(state.activationRequests).toEqual([]);
  });

  it("surfaces the safe error envelope without a success when the endpoint fails", async () => {
    const { state, handlers } = antigravityHandlers({ activationStatus: 500 });
    server.use(...handlers);
    const user = userEvent.setup();

    renderSection();
    const row = (await screen.findAllByTestId("provider-account-row"))[0]!;
    await user.click(within(row).getByTestId("provider-account-activate-antigravity"));

    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1));
    expect(toastError).toHaveBeenCalledWith("Activation store unavailable");
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(toastWarning).not.toHaveBeenCalled();
    expect(state.activationRequests).toEqual(["antigravity-acct-1"]);
    // The badge stays on its stored state: a failed request activates nothing.
    expect(
      within(row).getByTestId("provider-account-activation-antigravity_account_activation"),
    ).toHaveTextContent("Account activation: Not activated");
    await waitFor(() =>
      expect(within(row).getByTestId("provider-account-activate-antigravity")).toBeEnabled(),
    );
  });
});
