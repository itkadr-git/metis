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
const PROMO_START_PATH = "/api/provider-accounts/antigravity/promo/:accountKey/start";
const PROMO_COMPLETE_PATH = "/api/provider-accounts/antigravity/promo/:accountKey/complete";
const OFFICIAL_PLANS_URL = "https://one.google.com/about/google-ai-plans/";

function activation(overrides: Partial<ProviderActivation> = {}): ProviderActivation {
  return {
    provider: "antigravity",
    accountKey: "antigravity-acct-1",
    program: "antigravity_promo",
    state: "not_activated",
    createdAt: "2026-01-02T03:04:05Z",
    updatedAt: "2026-01-02T03:04:05Z",
    ...overrides,
  };
}

/**
 * The real promo route behavior over msw: start always answers the official
 * plans URL; complete answers from a scripted queue so tests drive pending,
 * activated and typed refusals without a probe.
 */
function createPromoStore() {
  const state = {
    startRequests: [] as string[],
    completeRequests: [] as { accountKey: string; body: Record<string, unknown> }[],
    activationListRequests: 0,
    promoState: "not_activated" as ProviderActivation["state"],
    completeQueue: [] as { outcome: string; changed?: boolean }[],
  };
  const handlers = [
    http.get("/api/provider-accounts", () =>
      HttpResponse.json({
        accounts: [
          createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-1" }),
        ],
      }),
    ),
    http.get(ACTIVATIONS_PATH, () => {
      state.activationListRequests += 1;
      return HttpResponse.json({ activations: [activation({ state: state.promoState })] });
    }),
    http.post(PROMO_START_PATH, ({ params }) => {
      const { accountKey } = params as { accountKey: string };
      state.startRequests.push(accountKey);
      state.promoState = "pending";
      return HttpResponse.json({
        outcome: "pending",
        changed: true,
        plansUrl: OFFICIAL_PLANS_URL,
        campaignReference: null,
        denialReason: null,
        catalogModelCount: 0,
      });
    }),
    http.post(PROMO_COMPLETE_PATH, async ({ params, request }) => {
      const { accountKey } = params as { accountKey: string };
      const body = (await request.json()) as Record<string, unknown>;
      state.completeRequests.push({ accountKey, body });
      const next = state.completeQueue.shift() ?? { outcome: "activated", changed: true };
      if (next.outcome === "activated") {
        state.promoState = "activated";
      }
      return HttpResponse.json({
        changed: next.changed ?? true,
        plansUrl: null,
        denialReason: null,
        catalogModelCount: 12,
        outcome: next.outcome,
        campaignReference: (body.campaignReference as string | null) ?? null,
      });
    }),
  ];
  return { state, handlers };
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

async function openPromoDialog() {
  renderSection();
  const user = userEvent.setup();
  const row = await screen.findByTestId("provider-account-row");
  await user.click(within(row).getByTestId("provider-account-promo-action"));
  const dialog = await screen.findByTestId("provider-account-promo-dialog");
  return { user, row, dialog };
}

async function startAndConfirm(user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement) {
  expect(screen.queryByTestId("provider-account-promo-plans-link")).not.toBeInTheDocument();
  await user.click(within(dialog).getByTestId("provider-account-promo-start"));
  await within(dialog).findByTestId("provider-account-promo-plans-link");
  await user.click(within(dialog).getByTestId("provider-account-promo-confirm"));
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

describe("ProviderAccountsSection Antigravity promo dialog", () => {
  it("starts only on the explicit click and renders the official plans URL as an external link", async () => {
    const { state, handlers } = createPromoStore();
    server.use(...handlers);

    const { user, dialog } = await openPromoDialog();

    // Opening the dialog alone starts nothing: no request, no link, no popup.
    expect(state.startRequests).toEqual([]);
    expect(screen.queryByTestId("provider-account-promo-plans-link")).not.toBeInTheDocument();
    expect(within(dialog).getByTestId("provider-account-promo-start")).toBeEnabled();

    await user.click(within(dialog).getByTestId("provider-account-promo-start"));
    const link = await within(dialog).findByTestId("provider-account-promo-plans-link");
    expect(link).toHaveAttribute("href", OFFICIAL_PLANS_URL);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noreferrer");
    expect(dialog.textContent).toContain(OFFICIAL_PLANS_URL);
    expect(state.startRequests).toEqual(["antigravity-acct-1"]);
    expect(screen.queryByTestId("provider-account-promo-error")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-account-promo-pending")).not.toBeInTheDocument();
  });

  it("completes only after the explicit confirmation, carrying the optional campaign reference", async () => {
    const { state, handlers } = createPromoStore();
    server.use(...handlers);
    const { user, row, dialog } = await openPromoDialog();

    await user.click(within(dialog).getByTestId("provider-account-promo-start"));
    const complete = await within(dialog).findByTestId("provider-account-promo-complete");
    // No confirmation yet: the complete control stays disabled and sends nothing.
    expect(complete).toBeDisabled();
    expect(state.completeRequests).toEqual([]);

    await user.type(within(dialog).getByTestId("provider-account-promo-campaign"), "q4-bundle");
    await user.click(within(dialog).getByTestId("provider-account-promo-confirm"));
    expect(complete).toBeEnabled();
    await user.click(complete);

    await waitFor(() => expect(state.completeRequests).toHaveLength(1));
    expect(state.completeRequests[0]).toEqual({
      accountKey: "antigravity-acct-1",
      body: { confirmed: true, campaignReference: "q4-bundle" },
    });
    expect(toastSuccess).toHaveBeenCalledWith("Promo tariff activated");
    expect(toastWarning).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(
        within(row).getByTestId("provider-account-activation-antigravity_promo"),
      ).toHaveTextContent("Promo: Activated"),
    );
  });

  it("stays pending after entitlement_pending and completes again without a new start", async () => {
    const { state, handlers } = createPromoStore();
    state.completeQueue.push(
      { outcome: "entitlement_pending", changed: false },
      { outcome: "activated", changed: true },
    );
    server.use(...handlers);
    const { user, row, dialog } = await openPromoDialog();

    await user.click(within(dialog).getByTestId("provider-account-promo-start"));
    await within(dialog).findByTestId("provider-account-promo-plans-link");
    await user.click(within(dialog).getByTestId("provider-account-promo-confirm"));

    await user.click(within(dialog).getByTestId("provider-account-promo-complete"));
    const pending = await within(dialog).findByTestId("provider-account-promo-pending");
    expect(pending.textContent).toContain("The promo stays pending");
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    // The official URL stays visible while the flow is pending.
    expect(
      within(dialog).getByTestId("provider-account-promo-plans-link"),
    ).toHaveAttribute("href", OFFICIAL_PLANS_URL);

    // Retry the check: no new start request is involved.
    await user.click(within(dialog).getByTestId("provider-account-promo-complete"));
    await waitFor(() => expect(state.completeRequests).toHaveLength(2));
    expect(state.startRequests).toEqual(["antigravity-acct-1"]);
    expect(toastSuccess).toHaveBeenCalledWith("Promo tariff activated");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(
        within(row).getByTestId("provider-account-activation-antigravity_promo"),
      ).toHaveTextContent("Promo: Activated"),
    );
  });

  it("renders a typed refusal as a warning and never as success", async () => {
    const { state, handlers } = createPromoStore();
    state.completeQueue.push({ outcome: "probe_failed", changed: false });
    server.use(...handlers);
    const { user, dialog } = await openPromoDialog();

    await startAndConfirm(user, dialog);
    await user.click(within(dialog).getByTestId("provider-account-promo-complete"));

    const refusal = await within(dialog).findByTestId("provider-account-promo-outcome");
    expect(refusal.textContent).toContain("The upstream entitlement check failed");
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(toastWarning).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    // The record stays pending, so another confirmation attempt remains possible.
    expect(within(dialog).getByTestId("provider-account-promo-complete")).toBeEnabled();
    expect(state.promoState).toBe("pending");
  });

  it("shows the safe error envelope when the start request fails", async () => {
    let startRequests = 0;
    server.use(
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: [
            createProviderAccount({ provider: "antigravity", accountKey: "antigravity-acct-1" }),
          ],
        }),
      ),
      http.get(ACTIVATIONS_PATH, () => HttpResponse.json({ activations: [] })),
      http.post(PROMO_START_PATH, () => {
        startRequests += 1;
        return HttpResponse.json(
          {
            error: { code: "provider_account_rejected", message: "Promo store unavailable" },
          },
          { status: 500 },
        );
      }),
    );
    const { dialog } = await openPromoDialog();
    const user = userEvent.setup();

    await user.click(within(dialog).getByTestId("provider-account-promo-start"));

    const error = await within(dialog).findByTestId("provider-account-promo-error");
    expect(error.textContent).toContain("Promo store unavailable");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(startRequests).toBe(1);
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(screen.queryByTestId("provider-account-promo-plans-link")).not.toBeInTheDocument();
  });

  it("keeps the promo action disabled without write access", async () => {
    useAuthStore.setState({
      initialized: true,
      authenticated: true,
      role: "admin",
      permissions: ["read", "accounts:read:all", "conversations:read:all", "dashboard:read:all"],
      canWrite: false,
    });
    const { state, handlers } = createPromoStore();
    server.use(...handlers);

    renderSection();
    const row = await screen.findByTestId("provider-account-row");

    expect(within(row).getByTestId("provider-account-promo-action")).toBeDisabled();
    expect(state.startRequests).toEqual([]);
    expect(state.completeRequests).toEqual([]);
  });
});
