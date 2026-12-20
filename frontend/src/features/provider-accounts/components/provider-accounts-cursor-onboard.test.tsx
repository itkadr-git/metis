import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import {
  ADMIN_PERMISSIONS,
  createProviderAccount,
} from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const CURSOR_ONBOARD_PATH = "/api/provider-accounts/cursor/onboard";
const GENERIC_ONBOARD_PATH = "/api/provider-accounts/onboard";
const API_KEY_SECRET = "sk-cursor-user-api-secret";
const SAFE_UPSTREAM_TEXT = "UPSTREAM-DISPLAY-MESSAGE-SECRET";

/**
 * The safe usage proof the backend sends, plus upstream text fields planted at
 * the top level, inside the plan block, and as a raw payload echo. Every one of
 * them must be dropped by the response schema and never reach the DOM.
 */
const CURSOR_USAGE_WITH_UPSTREAM_TEXT = {
  billingCycleStartMs: 1767225600000, // 2026-01-01T00:00:00Z
  billingCycleEndMs: 1770000000000,
  enabled: true,
  planUsage: {
    totalSpendCents: 2000,
    includedSpendCents: 1300,
    bonusSpendCents: 0,
    remainingCents: 700,
    limitCents: 2000,
    autoPercentUsed: 10.5,
    apiPercentUsed: 54.5,
    totalPercentUsed: 65,
    displayMessage: SAFE_UPSTREAM_TEXT,
    limitType: "SPEND_LIMIT",
  },
  spendLimitUsage: null,
  rawPayload: SAFE_UPSTREAM_TEXT,
};

function cursorSuccessResponse() {
  return {
    account: createProviderAccount({ provider: "cursor", accountKey: "cursor-acct-1" }),
    created: true,
    previousState: null,
    usage: CURSOR_USAGE_WITH_UPSTREAM_TEXT,
    displayMessage: SAFE_UPSTREAM_TEXT,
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

async function openCursorForm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByTestId("provider-accounts-add"));
  const dialog = screen.getByRole("dialog");
  await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
  await user.click(await screen.findByRole("option", { name: "Cursor" }));
  return dialog;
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

describe("ProviderAccountsSection Cursor onboarding", () => {
  it("creates a Cursor account through the dedicated route with only the API key", async () => {
    const cursorBodies: Record<string, unknown>[] = [];
    const genericBodies: Record<string, unknown>[] = [];
    let stored = false;
    server.use(
      http.post(CURSOR_ONBOARD_PATH, async ({ request }) => {
        cursorBodies.push((await request.json()) as Record<string, unknown>);
        stored = true;
        return HttpResponse.json(cursorSuccessResponse());
      }),
      http.post(GENERIC_ONBOARD_PATH, async ({ request }) => {
        genericBodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({
          account: createProviderAccount(),
          created: true,
          previousState: null,
        });
      }),
      http.get("/api/provider-accounts", () =>
        HttpResponse.json({
          accounts: stored
            ? [createProviderAccount({ provider: "cursor", accountKey: "cursor-acct-1" })]
            : [],
        }),
      ),
    );
    const user = userEvent.setup();

    renderSection();
    const dialog = await openCursorForm(user);
    expect(screen.queryByLabelText("Access token")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Refresh token")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("ID token (optional)")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Email (optional)")).not.toBeInTheDocument();

    await user.type(within(dialog).getByLabelText("Account key"), "cursor-acct-1");
    await user.type(within(dialog).getByLabelText("Cursor user API key"), API_KEY_SECRET);
    await user.click(within(dialog).getByRole("button", { name: "Add account" }));

    await waitFor(() => expect(cursorBodies).toHaveLength(1));
    expect(Object.keys(cursorBodies[0]).sort()).toEqual(["accountKey", "apiKey"]);
    expect(cursorBodies[0]).toEqual({ accountKey: "cursor-acct-1", apiKey: API_KEY_SECRET });
    expect(genericBodies).toHaveLength(0);
    expect(await screen.findByTestId("provider-account-row")).toBeInTheDocument();
    expect(screen.getByText("cursor-acct-1")).toBeInTheDocument();
  });

  it("clears the Cursor API key after success and on close", async () => {
    server.use(
      http.post(CURSOR_ONBOARD_PATH, () => HttpResponse.json(cursorSuccessResponse())),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
    );
    const user = userEvent.setup();

    renderSection();
    const dialog = await openCursorForm(user);
    await user.type(within(dialog).getByLabelText("Account key"), "cursor-acct-1");
    await user.type(within(dialog).getByLabelText("Cursor user API key"), API_KEY_SECRET);
    await user.click(within(dialog).getByRole("button", { name: "Add account" }));

    expect(await screen.findByTestId("cursor-onboard-success")).toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Cursor user API key")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(API_KEY_SECRET);

    await user.click(within(dialog).getByTestId("cursor-usage-close"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await user.click(screen.getByTestId("provider-accounts-add"));
    const reopened = screen.getByRole("dialog");
    expect(await within(reopened).findByLabelText("Cursor user API key")).toHaveValue("");
    expect(within(reopened).getByLabelText("Account key")).toHaveValue("");
    expect(document.body.textContent).not.toContain(API_KEY_SECRET);
  });

  it("keeps the generic token form and endpoint for non-Cursor providers", async () => {
    const cursorBodies: Record<string, unknown>[] = [];
    const genericBodies: Record<string, unknown>[] = [];
    server.use(
      http.post(CURSOR_ONBOARD_PATH, async ({ request }) => {
        cursorBodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json(cursorSuccessResponse());
      }),
      http.post(GENERIC_ONBOARD_PATH, async ({ request }) => {
        genericBodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({
          account: createProviderAccount({ provider: "grok", accountKey: "grok-new" }),
          created: true,
          previousState: null,
        });
      }),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
    );
    const user = userEvent.setup();

    renderSection();
    await user.click(await screen.findByTestId("provider-accounts-add"));
    const dialog = screen.getByRole("dialog");
    // Visiting Cursor first must not leave token fields behind when switching back.
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Grok" }));

    expect(within(dialog).getByLabelText("Access token")).toHaveAttribute("type", "password");
    expect(within(dialog).getByLabelText("Refresh token")).toHaveAttribute("type", "password");
    expect(within(dialog).getByLabelText("ID token (optional)")).toHaveAttribute("type", "password");
    expect(within(dialog).queryByLabelText("Cursor user API key")).not.toBeInTheDocument();

    await user.type(within(dialog).getByLabelText("Account key"), "grok-new");
    await user.type(within(dialog).getByLabelText("Access token"), "sk-access-value");
    await user.type(within(dialog).getByLabelText("Refresh token"), "rt-refresh-value");
    await user.click(within(dialog).getByRole("button", { name: "Add account" }));

    await waitFor(() => expect(genericBodies).toHaveLength(1));
    expect(genericBodies[0]).toMatchObject({
      provider: "grok",
      accountKey: "grok-new",
      accessToken: "sk-access-value",
      refreshToken: "rt-refresh-value",
    });
    expect(cursorBodies).toHaveLength(0);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("keeps the dialog open on failure without echoing the API key", async () => {
    server.use(
      http.post(CURSOR_ONBOARD_PATH, () =>
        HttpResponse.json(
          { error: { code: "cursor_upstream_refused", message: "Cursor rejected the credentials" } },
          { status: 401 },
        ),
      ),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
    );
    const user = userEvent.setup();

    renderSection();
    const dialog = await openCursorForm(user);
    await user.type(within(dialog).getByLabelText("Account key"), "cursor-acct-1");
    await user.type(within(dialog).getByLabelText("Cursor user API key"), API_KEY_SECRET);
    await user.click(within(dialog).getByRole("button", { name: "Add account" }));

    expect(await screen.findByText("Cursor rejected the credentials")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    // The masked value is kept for a corrected retry, and it is never echoed as text.
    expect(within(dialog).getByDisplayValue(API_KEY_SECRET)).toHaveAttribute("type", "password");
    expect(document.body.textContent).not.toContain(API_KEY_SECRET);
  });

  it("renders the safe usage summary without upstream text", async () => {
    server.use(
      http.post(CURSOR_ONBOARD_PATH, () => HttpResponse.json(cursorSuccessResponse())),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
    );
    const user = userEvent.setup();

    renderSection();
    const dialog = await openCursorForm(user);
    await user.type(within(dialog).getByLabelText("Account key"), "cursor-acct-1");
    await user.type(within(dialog).getByLabelText("Cursor user API key"), API_KEY_SECRET);
    await user.click(within(dialog).getByRole("button", { name: "Add account" }));

    const summary = await screen.findByTestId("cursor-usage-summary");
    expect(screen.getByTestId("cursor-onboard-success")).toHaveTextContent("cursor-acct-1");
    expect(screen.getByTestId("cursor-usage-included")).toHaveTextContent("$13.00");
    expect(screen.getByTestId("cursor-usage-remaining")).toHaveTextContent("$7.00");
    expect(screen.getByTestId("cursor-usage-total-percent")).toHaveTextContent("65%");
    expect(screen.getByTestId("cursor-usage-cycle")).toHaveTextContent("2026");
    expect(screen.getByTestId("cursor-usage-enabled")).toHaveTextContent("Usage tracking enabled");
    // Upstream text must be dropped by the response schema, not just hidden.
    expect(summary.textContent).not.toContain(SAFE_UPSTREAM_TEXT);
    expect(document.body.textContent).not.toContain(SAFE_UPSTREAM_TEXT);
    expect(document.body.textContent).not.toContain(API_KEY_SECRET);
    void dialog;
  });

});
