import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";

import { AccountsPage } from "@/features/accounts/components/accounts-page";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { useAccountQuotaDisplayStore } from "@/hooks/use-account-quota-display";
import { ADMIN_PERMISSIONS, createUpstreamProxyAdmin } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import type { AccountSummary } from "@/features/accounts/schemas";

vi.mock("@/features/accounts/components/account-routing-observation", () => ({
  AccountRoutingObservation: () => <div>Local routing observation</div>,
}));

vi.mock("@/features/provider-accounts/hooks/use-provider-accounts", () => ({
  useProviderAccounts: vi.fn(() => ({
    data: { accounts: [] },
    isPending: false,
    isSuccess: true,
    error: null,
  })),
  useCursorOnboard: vi.fn(() => ({
    cursorOnboardMutation: { isPending: false, error: null, reset: vi.fn() },
    onboardCursor: vi.fn(),
  })),
  useProviderAccountMutations: vi.fn(() => ({
    onboardMutation: { isPending: false, error: null, mutateAsync: vi.fn(), reset: vi.fn() },
    deleteMutation: { isPending: false, error: null, mutateAsync: vi.fn() },
    stateMutation: { isPending: false, error: null, mutateAsync: vi.fn(), variables: undefined },
  })),
}));

vi.mock("@/features/provider-accounts/hooks/use-grok-device-auth", () => ({
  useGrokDeviceAuth: vi.fn(() => ({
    state: {
      status: "idle",
      flowId: null,
      verificationUrl: null,
      userCode: null,
      intervalSeconds: null,
      expiresInSeconds: null,
      errorMessage: null,
    },
    start: vi.fn(),
    reset: vi.fn(),
  })),
}));

vi.mock("@/features/accounts/hooks/use-accounts", () => ({
  useAccounts: vi.fn(),
  useAccountTrends: vi.fn(() => ({ data: null })),
  useAccountUsageResetCredits: vi.fn(() => ({
    data: { rateLimitResetCredits: { availableCount: 3 } },
    isFetching: false,
    error: null,
  })),
}));

vi.mock("@/features/accounts/hooks/use-oauth", () => ({
  useOauth: vi.fn(() => ({
    state: {
      status: "idle",
      method: null,
      authorizationUrl: null,
      callbackUrl: null,
      verificationUrl: null,
      userCode: null,
      deviceAuthId: null,
      intervalSeconds: null,
      expiresInSeconds: null,
      errorMessage: null,
    },
    start: vi.fn(),
    complete: vi.fn(),
    manualCallback: vi.fn(),
    reset: vi.fn(),
  })),
}));

vi.mock("@/features/settings/hooks/use-settings", () => ({
  useSettings: vi.fn(() => ({
    settingsQuery: {
      data: {
        showResetCreditBadges: true,
        showResetCreditExpiryBadge: true,
      },
      error: null,
    },
  })),
  useUpstreamProxyAdmin: vi.fn(() => ({
    upstreamProxyQuery: { data: null, error: null },
    accountBindingMutation: {
      isPending: false,
      error: null,
      mutateAsync: vi.fn(),
    },
    testEndpointMutation: {
      isPending: false,
      error: null,
      mutateAsync: vi.fn(),
    },
  })),
}));

const { useProviderAccounts } = await import("@/features/provider-accounts/hooks/use-provider-accounts");
const providerQuery = useProviderAccounts as unknown as ReturnType<typeof vi.fn>;
const { useAccounts } = await import("@/features/accounts/hooks/use-accounts");
const mockedUseAccounts = useAccounts as unknown as ReturnType<typeof vi.fn>;
const { useUpstreamProxyAdmin } = await import("@/features/settings/hooks/use-settings");
const mockedUseUpstreamProxyAdmin = useUpstreamProxyAdmin as unknown as ReturnType<typeof vi.fn>;

function mockAccountsQuery(accounts: AccountSummary[]) {
  mockedUseAccounts.mockReturnValue({
    accountsQuery: { data: accounts, error: null, refetch: vi.fn() },
    importMutation: idleMutation(),
    pauseMutation: idleMutation(),
    resumeMutation: idleMutation(),
    probeMutation: idleMutation(),
    usageResetMutation: idleMutation(),
    deleteMutation: idleMutation(),
    exportAuthMutation: idleMutation(),
    setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
    limitWarmupMutation: idleMutation(),
    routingPolicyMutation: idleMutation(),
    updateMutation: idleMutation(),
    redeemAllResetCreditsMutation: idleMutation(),
  } as unknown as ReturnType<typeof useAccounts>);
}

function idleMutation() {
  return {
    isPending: false,
    error: null,
    mutateAsync: vi.fn(),
  };
}

function account(overrides: Partial<AccountSummary>): AccountSummary {
  return {
    accountId: "acc-default",
    email: "default@example.com",
    displayName: "Default",
    planType: "plus",
    status: "active",
    additionalQuotas: [],
    limitWarmupEnabled: false,
    ...overrides,
  };
}

describe("AccountsPage", () => {
  it("blocks subscription editing across account remounts while a save is pending", () => {
    const accounts = [account({ accountId: "acc-a", displayName: "Account A" }), account({ accountId: "acc-b", displayName: "Account B" })];
    mockAccountsQuery(accounts);
    const result = (mockedUseAccounts as () => ReturnType<typeof useAccounts>)();
    mockedUseAccounts.mockReturnValue({ ...result, subscriptionInfoMutation: { ...idleMutation(), isPending: true } });
    const view = render(<MemoryRouter><AccountsPage /></MemoryRouter>);
    expect(screen.getByRole("button", { name: "Subscription" })).toBeDisabled();
    view.unmount();
    render(<MemoryRouter initialEntries={["/accounts?account=acc-b"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByRole("button", { name: "Subscription" })).toBeDisabled();
  });
  beforeEach(() => {
    // The auth store starts least-privilege; these cases exercise admin actions.
    useAuthStore.setState({
      initialized: true,
      authenticated: true,
      role: "admin",
      permissions: ADMIN_PERMISSIONS,
      canWrite: true,
    });
    providerQuery.mockReturnValue({ data: { accounts: [] }, isPending: false, isSuccess: true, error: null, refetch: vi.fn() });
    useAccountQuotaDisplayStore.setState({ quotaDisplay: "weekly" });
    vi.spyOn(Date, "now").mockReturnValue(
      new Date("2026-01-01T12:00:00.000Z").getTime(),
    );
  });

  afterEach(() => {
    localStorage.removeItem("codex-lb-account-sort");
    vi.restoreAllMocks();
    act(() => useAuthStore.setState({ role: "admin", permissions: ADMIN_PERMISSIONS, canWrite: true }));
  });

  it("keeps the upstream-proxy admin query idle and hides OAuth help for read-only guests", () => {
    useAuthStore.setState({ role: "guest", permissions: ["read"], canWrite: false, initialized: true });
    // Guests receive a masked identity: no ChatGPT account/workspace ids and a redacted email.
    mockAccountsQuery([
      account({
        accountId: "acc-masked",
        email: "m***@example.com",
        displayName: "m***@example.com",
        chatgptAccountId: null,
        workspaceId: null,
      }),
    ]);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(mockedUseUpstreamProxyAdmin).toHaveBeenCalledWith({ enabled: false });
    expect(screen.queryByRole("button", { name: "Need help?" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add account" })).toBeDisabled();
    expect(screen.getByRole("heading", { name: "m***@example.com" })).toBeInTheDocument();
    expect(screen.getAllByText(/Personal \/ unknown workspace/).length).toBeGreaterThan(0);
  });

  it("does not render cached upstream-proxy data in the proxy-binding panel for read-only guests", () => {
    useAuthStore.setState({ role: "guest", permissions: ["read"], canWrite: false, initialized: true });
    // `enabled: false` only stops fetching; an earlier admin session's response
    // can still be in the cache and must not reach the panel.
    mockedUseUpstreamProxyAdmin.mockReturnValue({
      upstreamProxyQuery: { data: createUpstreamProxyAdmin(), error: null },
      accountBindingMutation: { isPending: false, error: null, mutateAsync: vi.fn() },
      testEndpointMutation: { isPending: false, error: null, mutateAsync: vi.fn() },
    });
    mockAccountsQuery([account({ accountId: "acc_primary" })]);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(screen.getByRole("heading", { name: "Accounts" })).toBeInTheDocument();
    expect(screen.queryByText("Proxy binding")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Account proxy pool" })).not.toBeInTheDocument();
    expect(screen.queryByText("Primary pool")).not.toBeInTheDocument();
  });

  it("renders the proxy-binding panel from upstream-proxy data for writers", () => {
    mockedUseUpstreamProxyAdmin.mockReturnValue({
      upstreamProxyQuery: { data: createUpstreamProxyAdmin(), error: null },
      accountBindingMutation: { isPending: false, error: null, mutateAsync: vi.fn() },
      testEndpointMutation: { isPending: false, error: null, mutateAsync: vi.fn() },
    });
    mockAccountsQuery([account({ accountId: "acc_primary" })]);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(screen.getByText("Proxy binding")).toBeInTheDocument();
  });

  it("enables the upstream-proxy admin query and shows OAuth help for writers", () => {
    mockAccountsQuery([account({})]);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(mockedUseUpstreamProxyAdmin).toHaveBeenCalledWith({ enabled: true });
    expect(screen.getByRole("button", { name: "Need help?" })).toBeInTheDocument();
  });

  it("shows one inventory with saved counts and no unrelated controls on a provider tab", async () => {
    const user = userEvent.setup();
    mockAccountsQuery(Array.from({ length: 224 }, (_, i) => account({ accountId: `codex-${i}` })));
    const data = { accounts: [{ provider: "grok", accountKey: "grok-demo", state: "active" }] };
    providerQuery.mockReturnValue({ data, isSuccess: true, isPending: false, error: null });
    render(<MemoryRouter initialEntries={["/accounts?provider=grok"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByTestId("provider-tab-all")).toHaveTextContent("225");
    expect(screen.getByTestId("provider-tab-codex")).toHaveTextContent("224");
    expect(screen.getByTestId("provider-tab-grok")).toHaveTextContent("1");
    expect(screen.getByText("grok-demo")).toBeInTheDocument();
    expect(screen.queryByText("Local routing observation")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("provider-tab-gemini"));
    expect(screen.queryByText("grok-demo")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-add")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-grok-device")).not.toBeInTheDocument();
  });

  it("hides provider counts and cached rows immediately on permission loss", () => {
    mockAccountsQuery([account({})]);
    providerQuery.mockReturnValue({ data: { accounts: [{ provider: "grok", accountKey: "cached-key", state: "active" }] }, isSuccess: true });
    const view = render(<MemoryRouter initialEntries={["/accounts?provider=grok"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByText("cached-key")).toBeVisible();
    act(() => useAuthStore.setState({ permissions: ["accounts:read:all"] }));
    expect(screen.queryByText("cached-key")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-tab-grok")).not.toBeInTheDocument();
    expect(screen.getByText("You do not have access to the provider list.")).toBeInTheDocument();
    expect(screen.getByTestId("accounts-layout")).toBeVisible();
    view.unmount();
  });

  it("drops checked rows on a provider switch and restores the linked account", async () => {
    mockAccountsQuery([account({ accountId: "alpha" }), account({ accountId: "beta", displayName: "Beta" })]);
    const user = userEvent.setup();
    render(<MemoryRouter initialEntries={["/accounts?selected=beta"]}><AccountsPage /></MemoryRouter>);
    const getCheck = () => within(screen.getByTestId("account-list-scroll-region")).getAllByRole("checkbox")[0]!;
    await user.click(getCheck());
    expect(getCheck()).toBeChecked();
    await user.click(screen.getByTestId("provider-tab-cursor"));
    expect(screen.queryByTestId("accounts-layout")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("provider-tab-codex"));
    expect(getCheck()).not.toBeChecked();
    expect(screen.getByRole("heading", { name: "Beta" })).toBeVisible();
  });

  it("separates automatic Grok progress from manual sign-in and catalog actions", async () => {
    const user = userEvent.setup();
    mockAccountsQuery([]);
    const refetch = vi.fn();
    const rows = [
      { accountKey: "held", sourceSetup: { status: "syncing", accessRecovery: "renewing" } },
      { accountKey: "waiting", sourceSetup: { status: "syncing", accessRecovery: "retry", retryNotBefore: "2027-01-02T10:03:00Z" } },
      { accountKey: "rejected", sourceSetup: { status: "reauth_required", accessRecovery: "rejected" } },
      { accountKey: "catalog", sourceSetup: { status: "catalog_unavailable" } },
    ].map((row) => ({ ...row, state: "active", provider: "grok" }));
    providerQuery.mockReturnValue({ data: { accounts: rows }, isSuccess: true, error: null, refetch });
    render(<MemoryRouter initialEntries={["/accounts?provider=grok&issue=retry"]}><AccountsPage /></MemoryRouter>);
    const issue = (name: string) => screen.getByTestId(`account-issue-${name}`);
    expect(issue("attention")).toHaveTextContent("2");
    expect(issue("retry")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("provider-account-row")).toHaveTextContent("waiting");
    await user.click(screen.getByRole("button", { name: "Refresh Grok status" }));
    expect(refetch).toHaveBeenCalledOnce();
    for (const [group, account] of [["renewing", "held"], ["reauth", "rejected"], ["source", "catalog"]]) {
      expect(issue(group)).toHaveTextContent("1");
      await user.click(issue(group));
      expect(screen.getByTestId("provider-account-row")).toHaveTextContent(account);
    }
    expect(screen.getByRole("button", { name: "Retry Grok model sync" })).toBeVisible();
    await user.click(issue("attention"));
    expect(screen.getAllByTestId("provider-account-row")).toHaveLength(2);
    expect(screen.queryByTestId("grok-retry-time")).toBeNull();
  });

  it("opens the current issue union once per identity and narrows it without selecting a healthy record", async () => {
    const user = userEvent.setup();
    mockAccountsQuery([
      account({ accountId: "ok", email: "ok@example.test" }),
      account({ accountId: "twice", status: "reauth_required", subscriptionExpiresOn: "2020-01-01" }),
      account({ accountId: "limited", status: "active", storedStatus: "rate_limited" }),
      account({ accountId: "paused", status: "paused" }),
    ]);
    providerQuery.mockReturnValue({ data: { accounts: [
      { provider: "grok", accountKey: "same", state: "active", sourceSetup: { status: "reauth_required", models: [] } },
      { provider: "cursor", accountKey: "same", state: "active", sourceSetup: { status: "source_disabled", models: [] } },
      { provider: "grok", accountKey: "paused", state: "paused", sourceSetup: { status: "reauth_required", models: [] } },
    ] }, isSuccess: true, error: null });
    render(<MemoryRouter initialEntries={["/accounts?issue=attention"]}><AccountsPage /></MemoryRouter>);
    const issue = (name: string) => screen.getByTestId(`account-issue-${name}`);
    expect(issue("attention")).toHaveTextContent("4");
    expect(issue("reauth")).toHaveTextContent("2");
    expect(issue("limited")).toHaveTextContent("1");
    expect(issue("expired")).toHaveTextContent("1");
    expect(issue("source")).toHaveTextContent("1");
    expect(screen.getAllByTestId("provider-account-row")).toHaveLength(2);
    expect(within(screen.getByTestId("account-list-scroll-region")).getAllByRole("checkbox")).toHaveLength(2);
    expect(screen.queryByText("Local routing observation")).not.toBeInTheDocument();
    await user.click(issue("limited"));
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("account-list-scroll-region")).getAllByRole("checkbox")).toHaveLength(1);
    expect(screen.getByTestId("provider-tab-all")).toHaveTextContent("7");
    await user.click(issue("source"));
    expect(screen.getByTestId("provider-account-row")).toHaveTextContent("Cursor");
    expect(screen.queryByTestId("provider-accounts-grok-device")).not.toBeInTheDocument();
    expect(screen.queryByTestId("accounts-layout")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("provider-tab-grok"));
    expect(issue("attention")).toHaveTextContent("1");
    expect(screen.getAllByTestId("provider-account-row")).toHaveLength(2);
  });

  it.each([
    ["total", ["active", "warning", "expired", "paused"]],
    ["active", ["active"]], ["routable", ["active", "warning"]], ["unavailable", ["expired", "paused"]],
    ["reauthRoutable", ["warning"]], ["reauthUnavailable", ["expired"]],
  ] as const)("opens only the %s Codex pool records without picking a default account", (group, expected) => {
    mockAccountsQuery([
      account({ accountId: "active", storedStatus: "active", status: "quota_exceeded", poolRoutable: true }),
      account({ accountId: "warning", status: "reauth_required", poolRoutable: true }),
      account({ accountId: "expired", status: "reauth_required", poolRoutable: false }),
      account({ accountId: "paused", status: "paused", poolRoutable: false }),
    ]);
    render(<MemoryRouter initialEntries={[`/accounts?provider=codex&availability=${group}`]}><AccountsPage /></MemoryRouter>);
    const list = within(screen.getByTestId("account-list-scroll-region"));
    expect(list.getAllByRole("checkbox")).toHaveLength(expected.length);
    for (const id of expected) expect(list.getByRole("checkbox", { name: `Select ${id}` })).toBeVisible();
    expect(screen.getByTestId("provider-tab-codex")).toHaveTextContent("4");
    expect(screen.getByTestId("account-issue-reauth")).toHaveTextContent("2");
    expect(screen.queryByText("Local routing observation")).not.toBeInTheDocument();
  });

  it("distinguishes empty, partial and restricted availability without selecting other rows", () => {
    const url = "/accounts?provider=codex&availability=reauthUnavailable&selected=working";
    mockAccountsQuery([account({ accountId: "working", poolRoutable: true })]);
    const view = render(<MemoryRouter initialEntries={[url]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByText("No matching accounts")).toBeVisible();
    expect(screen.queryByTestId("accounts-layout")).toBeNull();
    mockAccountsQuery([account({ status: "reauth_required" })]);
    view.rerender(<MemoryRouter initialEntries={[url]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByText(/Group data is unavailable/)).toBeVisible();
    expect(screen.queryByTestId("accounts-layout")).toBeNull();
    act(() => useAuthStore.setState({ permissions: ["accounts:read:all"] }));
    expect(screen.getByText(/account management access/)).toBeVisible();
    expect(screen.queryByTestId("accounts-layout")).toBeNull();
  });

  it("clears availability and selection when changing issues or providers", async () => {
    const user = userEvent.setup();
    mockAccountsQuery([account({ accountId: "healthy", email: "good@example.test", poolRoutable: true }),
      account({ accountId: "again", status: "reauth_required", poolRoutable: true })]);
    const current = "/accounts?provider=codex&availability=routable";
    const view = render(<MemoryRouter initialEntries={[current]}><AccountsPage /></MemoryRouter>);
    await user.click(screen.getByRole("checkbox", { name: "Select again" }));
    await user.type(screen.getByPlaceholderText("Search accounts..."), "good");
    expect(screen.queryByRole("checkbox", { name: "Select again" })).toBeNull();
    await user.click(screen.getByTestId("account-issue-reauth"));
    expect(screen.getByRole("checkbox", { name: "Select again" })).not.toBeChecked();
    expect(screen.queryByRole("checkbox", { name: "Select healthy" })).toBeNull();
    expect(screen.queryByText("Clear availability filter")).toBeNull();
    view.unmount();
    render(<MemoryRouter initialEntries={[current]}><AccountsPage /></MemoryRouter>);
    await user.click(screen.getByTestId("provider-tab-grok"));
    expect(screen.queryByText("Clear availability filter")).toBeNull();
    expect(screen.queryByTestId("accounts-layout")).toBeNull();
  });

  it("keeps empty and inaccessible issue links from selecting an unrelated Codex account", () => {
    mockAccountsQuery([account({ accountId: "healthy" })]);
    const view = render(<MemoryRouter initialEntries={["/accounts?provider=grok&issue=reauth&selected=healthy"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByText("No matching issues in this group")).toBeVisible();
    expect(screen.queryByTestId("accounts-layout")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-add")).not.toBeInTheDocument();
    act(() => useAuthStore.setState({ permissions: ["accounts:read:all"] }));
    expect(screen.getByText("You do not have access to the provider list.")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Default" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("account-issue-reauth")).not.toBeInTheDocument();
    expect(screen.queryByTestId("accounts-layout")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "ChatGPT / Codex" })).toHaveAttribute("href", "/accounts?provider=codex");
    view.unmount();
  });

  it("withholds the union when the provider read fails and keeps only matching Codex rows", () => {
    mockAccountsQuery([account({ accountId: "expired", subscriptionExpiresOn: "2020-01-01" }), account({ accountId: "ok" })]);
    providerQuery.mockReturnValue({ data: { accounts: [{ provider: "grok", accountKey: "old", state: "banned" }] },
      isSuccess: false, error: new Error("Unavailable"), refetch: vi.fn() });
    render(<MemoryRouter initialEntries={["/accounts?issue=attention"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByTestId("account-issue-attention")).toHaveTextContent("—");
    expect(screen.getByText("Issue totals are unavailable until both lists load.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Select expired" })).toBeVisible();
    expect(screen.queryByRole("checkbox", { name: "Select ok" })).not.toBeInTheDocument();
  });

  it("keeps a failed refresh distinct from zero and refuses to reuse stale provider rows", async () => {
    mockAccountsQuery([account({})]);
    const refetch = vi.fn();
    providerQuery.mockReturnValue({
      data: { accounts: [{ provider: "grok", accountKey: "stale-key", state: "active" }] },
      isSuccess: false, isPending: false, error: new Error("Unavailable"), refetch,
    });
    render(<MemoryRouter initialEntries={["/accounts?provider=unknown"]}><AccountsPage /></MemoryRouter>);
    expect(screen.getByTestId("provider-tab-all")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("provider-tab-all")).toHaveTextContent("—");
    expect(screen.getByTestId("provider-tab-codex")).toHaveTextContent("1");
    expect(screen.getByTestId("provider-tab-gemini")).toHaveTextContent("—");
    expect(screen.queryByText("stale-key")).not.toBeInTheDocument();
    expect(screen.queryByText("No provider accounts yet")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it("combines the plan filter with status and search", async () => {
    const user = userEvent.setup();
    mockAccountsQuery([
      account({ accountId: "plus-active", displayName: "Plus Active" }),
      account({ accountId: "plus-paused", displayName: "Plus Paused", status: "paused" }),
      account({ accountId: "free-active", displayName: "Free Active", planType: "free" }),
    ]);
    render(<MemoryRouter><AccountsPage /></MemoryRouter>);
    const list = within(screen.getByTestId("account-list-scroll-region"));

    await user.click(screen.getByRole("combobox", { name: "Filter accounts by plan" }));
    await user.click(screen.getByRole("option", { name: "Plus" }));
    await user.click(screen.getByRole("combobox", { name: "Filter accounts by status" }));
    await user.click(screen.getByRole("option", { name: "Active" }));

    expect(list.getByText("Plus Active")).toBeInTheDocument();
    expect(list.queryByText("Plus Paused")).not.toBeInTheDocument();
    expect(list.queryByText("Free Active")).not.toBeInTheDocument();
    await user.type(screen.getByPlaceholderText("Search accounts..."), "free");
    expect(list.getByText("No matching accounts")).toBeInTheDocument();
  });

  it("restores the selected sort when the page is remounted", async () => {
    const user = userEvent.setup();
    mockAccountsQuery([
      account({ accountId: "alpha", displayName: "Alpha" }),
      account({ accountId: "zulu", displayName: "Zulu" }),
    ]);
    const page = render(<MemoryRouter><AccountsPage /></MemoryRouter>);
    await user.click(screen.getByRole("combobox", { name: "Sort accounts" }));
    await user.click(screen.getByRole("option", { name: "Name (Z-A)" }));
    page.unmount();

    render(<MemoryRouter><AccountsPage /></MemoryRouter>);

    expect(screen.getByRole("combobox", { name: "Sort accounts" })).toHaveTextContent("Name (Z-A)");
    const list = within(screen.getByTestId("account-list-scroll-region"));
    expect(list.getAllByText(/^(Alpha|Zulu)$/).map((element) => element.textContent)).toEqual(["Zulu", "Alpha"]);
  });

  it("defaults the selected account to the first account after display sorting", () => {
    mockedUseAccounts.mockReturnValue({
      accountsQuery: {
        data: [
          account({
            accountId: "acc-api-first",
            email: "api-first@example.com",
            displayName: "API First",
            resetAtSecondary: "2026-01-01T13:00:00.000Z",
            windowMinutesSecondary: 10_080,
          }),
          account({
            accountId: "acc-visible-first",
            email: "visible-first@example.com",
            displayName: "Visible First",
            resetAtSecondary: "2026-01-01T12:10:00.000Z",
            windowMinutesSecondary: 10_080,
          }),
        ],
        error: null,
        refetch: vi.fn(),
      },
      importMutation: idleMutation(),
      pauseMutation: idleMutation(),
      resumeMutation: idleMutation(),
      probeMutation: idleMutation(),
      usageResetMutation: idleMutation(),
      deleteMutation: idleMutation(),
      exportAuthMutation: idleMutation(),
      setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
      limitWarmupMutation: idleMutation(),
      routingPolicyMutation: idleMutation(),
      updateMutation: idleMutation(),
    } as unknown as ReturnType<typeof useAccounts>);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(
      screen
        .getAllByText(/^(Visible First|API First)$/)
        .map((el) => el.textContent),
    ).toEqual(["Visible First", "API First", "Visible First"]);
    expect(
      screen.getByRole("heading", { name: "Visible First" }),
    ).toBeInTheDocument();
  });

  it("renders account panels with mobile-first responsive containment", () => {
    mockedUseAccounts.mockReturnValue({
      accountsQuery: {
        data: [
          account({
            accountId: "acc-long",
            email: "very.long.account.identity.for.mobile@example-enterprise-workspace.invalid",
            displayName: "very.long.account.identity.for.mobile@example-enterprise-workspace.invalid",
          }),
        ],
        error: null,
        refetch: vi.fn(),
      },
      importMutation: idleMutation(),
      pauseMutation: idleMutation(),
      resumeMutation: idleMutation(),
      probeMutation: idleMutation(),
      usageResetMutation: idleMutation(),
      deleteMutation: idleMutation(),
      exportAuthMutation: idleMutation(),
      setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
      limitWarmupMutation: idleMutation(),
      routingPolicyMutation: idleMutation(),
      updateMutation: idleMutation(),
    } as unknown as ReturnType<typeof useAccounts>);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    expect(screen.getByTestId("accounts-layout")).toHaveClass(
      "grid-cols-1",
      "min-w-0",
      "lg:grid-cols-[minmax(18rem,22rem)_minmax(0,1fr)]",
    );
    expect(screen.getByTestId("accounts-list-panel")).toHaveClass(
      "min-w-0",
      "min-h-0",
      "self-start",
    );
    expect(screen.getByTestId("accounts-list-panel")).not.toHaveClass("h-full");
    expect(screen.getByTestId("accounts-list-card")).not.toHaveClass("h-full");
    expect(screen.getByRole("heading", { name: /very\.long\.account/i })).toHaveClass(
      "min-w-0",
      "truncate",
    );
  });

  it("keeps helper instructions accessible when no accounts exist", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("/api/settings/runtime/connect-address", () => HttpResponse.json({ connectAddress: "metis.example.test" })),
    );

    mockedUseAccounts.mockReturnValue({
      accountsQuery: {
        data: [],
        error: null,
        refetch: vi.fn(),
      },
      importMutation: idleMutation(),
      pauseMutation: idleMutation(),
      resumeMutation: idleMutation(),
      probeMutation: idleMutation(),
      usageResetMutation: idleMutation(),
      deleteMutation: idleMutation(),
      exportAuthMutation: idleMutation(),
      setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
      limitWarmupMutation: idleMutation(),
      routingPolicyMutation: idleMutation(),
      updateMutation: idleMutation(),
    } as unknown as ReturnType<typeof useAccounts>);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole("button", { name: "Need help?" }));
    expect(screen.getByText("Windows OAuth Help")).toBeInTheDocument();
    expect(await screen.findByText("metis.example.test")).toBeInTheDocument();
  });

  it("opens automatic sign-in from Add account and refreshes accounts when closed", async () => {
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "cdkfast",
        onlinesimKeySet: false,
        onlinesimCountry: "27",
        links: { free: 0, used: 0, in_use: 0 },
      })),
    );
    mockAccountsQuery([account({})]);
    const mocked = (mockedUseAccounts as () => ReturnType<typeof useAccounts>)();
    const refetch = vi.fn();
    mockedUseAccounts.mockReturnValue({
      ...mocked,
      accountsQuery: { ...mocked.accountsQuery, refetch },
    });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <AccountsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Add account" }));
    await user.click(screen.getByRole("button", { name: /Automatic sign-in/ }));

    const dialog = await screen.findByRole("dialog", { name: "Automatic sign-in" });
    expect(within(dialog).getByRole("textbox", { name: "Account batch" })).toBeInTheDocument();
    expect(within(dialog).getAllByRole("heading", { name: "Automatic sign-in" })).toHaveLength(1);

    await user.click(within(dialog).getByRole("button", { name: "Close" }));

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Automatic sign-in" })).not.toBeInTheDocument());
    expect(refetch).toHaveBeenCalledOnce();
  });

  it("opens email recovery from the overview and targets only the selected account", async () => {
    const { useOauth: mockOauth } = await import("@/features/accounts/hooks/use-oauth");
    const start = vi.fn();
    const original = vi.mocked(mockOauth).getMockImplementation()!;
    vi.mocked(mockOauth).mockImplementation(() => ({ ...original(), start }));
    onTestFinished(() => { vi.mocked(mockOauth).mockReset(); });
    const records = ["first", "second", "old"].map((name, index) => ({
      n: index + 1, email: `${name}@example.org`, state: "active",
      emailRecoveryAccountId: name === "old" ? null : name,
      auto: { state: "parked", step: "email_code", halt: true, window: false },
    }));
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: records, poolReauthCount: 4 })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "manual", onlinesimKeySet: false, onlinesimCountry: "27", links: {},
      })),
    );
    mockAccountsQuery(records.map((row) => account({
      accountId: row.emailRecoveryAccountId ?? "old", email: row.email,
      status: row.emailRecoveryAccountId ? "reauth_required" : "active",
    })));
    const { deleteMutation } = (mockedUseAccounts as () => ReturnType<typeof useAccounts>)();
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/accounts?autologin=1&group=email"]}>
          <AccountsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const group = await screen.findByRole("region", { name: "Email code" });
    expect(await within(group).findByText("first@example.org")).toBeInTheDocument();
    expect(within(group).getByText("second@example.org")).toBeInTheDocument();
    expect(within(group).queryByText("old@example.org")).not.toBeInTheDocument();
    expect(start).not.toHaveBeenCalled();
    await user.click(within(group).getAllByRole("button", { name: "Remove from pool" })[1]);
    const confirm = await screen.findByRole("alertdialog", { name: "Delete account" });
    expect(within(confirm).getByText("second@example.org")).toBeInTheDocument();
    await user.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(deleteMutation.mutateAsync).not.toHaveBeenCalled();
    const reopened = await screen.findByRole("region", { name: "Email code" });
    await user.click(within(reopened).getAllByRole("button", { name: "Remove from pool" })[0]);
    const confirmed = await screen.findByRole("alertdialog", { name: "Delete account" });
    vi.mocked(deleteMutation.mutateAsync).mockResolvedValueOnce({ status: "deleted" });
    await user.click(within(confirmed).getByRole("button", { name: "Delete" }));
    expect(deleteMutation.mutateAsync).toHaveBeenCalledWith({
      accountId: "first", deleteHistory: false, expectedStatus: "reauth_required",
    });
    const returned = await screen.findByRole("region", { name: "Email code" });
    await user.click(within(returned).getAllByRole("button", { name: "Verify with OpenAI" })[1]);
    await user.click(await screen.findByRole("button", { name: "Start sign-in" }));
    expect(start).toHaveBeenCalledWith("browser", "second");
    expect(start).toHaveBeenCalledTimes(1);
  });

  it("confirms before resetting selected account usage", async () => {
    const user = userEvent.setup();
    const resetUsage = vi.fn().mockResolvedValue({
      status: "reset",
      accountId: "acc-reset",
      code: "reset",
      windowsReset: 2,
      usageWritten: true,
      primaryUsedPercentBefore: 100,
      primaryUsedPercentAfter: 2,
      secondaryUsedPercentBefore: 80,
      secondaryUsedPercentAfter: 0,
      accountStatusBefore: "rate_limited",
      accountStatusAfter: "active",
    });

    mockedUseAccounts.mockReturnValue({
      accountsQuery: {
        data: [
          account({
            accountId: "acc-reset",
            email: "reset@example.com",
            displayName: "Resettable",
            resetAtSecondary: "2026-01-01T13:00:00.000Z",
            windowMinutesSecondary: 10_080,
          }),
        ],
        error: null,
        refetch: vi.fn(),
      },
      importMutation: idleMutation(),
      pauseMutation: idleMutation(),
      resumeMutation: idleMutation(),
      probeMutation: idleMutation(),
      usageResetMutation: {
        isPending: false,
        error: null,
        mutateAsync: resetUsage,
      },
      deleteMutation: idleMutation(),
      exportAuthMutation: idleMutation(),
      setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
      limitWarmupMutation: idleMutation(),
      routingPolicyMutation: idleMutation(),
      updateMutation: idleMutation(),
    } as unknown as ReturnType<typeof useAccounts>);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole("button", { name: "Reset usage" }));

    const dialog = await screen.findByRole("alertdialog", { name: "Reset usage" });
    expect(resetUsage).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "Reset" }));

    await waitFor(() => {
      expect(resetUsage).toHaveBeenCalledWith({ accountId: "acc-reset" });
    });
  });

  it("opens an account test and sends the selected model in completion mode", async () => {
    const user = userEvent.setup();
    const probe = vi.fn().mockResolvedValue({
      status: "probed",
      accountId: "acc-probe",
      probeStatusCode: 200,
      primaryUsedPercentBefore: 10,
      primaryUsedPercentAfter: 9,
      secondaryUsedPercentBefore: 20,
      secondaryUsedPercentAfter: 19,
      accountStatusBefore: "active",
      accountStatusAfter: "active",
      model: "gpt-6-astra",
      outcome: "completed",
      latencyMs: 123,
    });

    mockedUseAccounts.mockReturnValue({
      accountsQuery: {
        data: [
          account({
            accountId: "acc-probe",
            email: "probe@example.com",
            displayName: "Probe account",
            resetAtSecondary: "2026-01-01T13:00:00.000Z",
            windowMinutesSecondary: 10_080,
          }),
        ],
        error: null,
        refetch: vi.fn(),
      },
      importMutation: idleMutation(),
      pauseMutation: idleMutation(),
      resumeMutation: idleMutation(),
      probeMutation: {
        isPending: false,
        error: null,
        mutateAsync: probe,
      },
      usageResetMutation: idleMutation(),
      deleteMutation: idleMutation(),
      exportAuthMutation: idleMutation(),
      setAliasMutation: idleMutation(),
    subscriptionInfoMutation: idleMutation(),
      limitWarmupMutation: idleMutation(),
      routingPolicyMutation: idleMutation(),
      updateMutation: idleMutation(),
    } as unknown as ReturnType<typeof useAccounts>);

    render(
      <MemoryRouter>
        <AccountsPage />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole("button", { name: "Test account" }));
    expect(probe).not.toHaveBeenCalled();
    await user.type(screen.getByRole("textbox", { name: "Model (optional)" }), "gpt-6-astra");
    await user.click(screen.getByRole("button", { name: "Run test" }));

    expect(probe).toHaveBeenCalledWith({ accountId: "acc-probe", model: "gpt-6-astra", mode: "completion" });
    expect(await screen.findByText("Response completed")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog", { name: "Reset usage" })).not.toBeInTheDocument();
  });
});
