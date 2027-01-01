// @vitest-environment jsdom
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, onTestFinished } from "vitest";

import { PoolSummary } from "@/features/dashboard/components/pool-summary";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createSessionUser } from "@/test/mocks/factories";
import i18n, { SUPPORTED_LANGUAGES } from "@/i18n";
import { renderWithProviders } from "@/test/utils";

const pool = {
  totalAccounts: 224,
  activeAccounts: 184,
  routableAccounts: 195,
  reauthRequiredAccounts: 14,
  autologinReadyAccounts: 0,
  autologinPendingAccounts: 1,
  autologinStoppedAccounts: 11,
  autologinAttentionAccounts: 67,
  autologinNeedsActionAccounts: 52,
  autologinErrorAccounts: 15,
  missingSigninCredentialsAccounts: 2,
  grokReauthRequiredAccounts: 1,
  expiredSubscriptionAccounts: 1,
  capacityCreditsPrimary: 450,
  capacityCreditsSecondary: 15_120,
  capacityCreditsMonthly: 2_268,
};

const breakdown = {
  reauthRoutableAccounts: 11,
  rateLimitedAccounts: 26,
  autologinRunningAccounts: 0,
  autologinQueuedAccounts: 0,
  autologinCooldownAccounts: 1,
  autologinEmailCodeAccounts: 3,
  autologinBlockedAccounts: 2,
  autologinAttentionReauthRecords: 11,
  autologinAttentionActiveRecords: 44,
  autologinAttentionLimitedRecords: 7,
};

function expectCount(label: string, value: string) {
  expect(screen.getByText(label).closest("dt")?.nextElementSibling?.textContent).toBe(value);
}

async function openRecords() {
  const trigger = screen.getByRole("button", { name: "Automatic sign-in records" });
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText("Automatic sign-in problems")).not.toBeInTheDocument();
  trigger.focus();
  await userEvent.keyboard("{Enter}");
  expect(trigger).toHaveAttribute("aria-expanded", "true");
  return trigger;
}

describe("PoolSummary", () => {
  beforeEach(() => {
    const previous = useAuthStore.getState();
    useAuthStore.setState({ initialized: true, authenticated: true, role: "admin", user: null, permissions: ADMIN_PERMISSIONS });
    onTestFinished(() => useAuthStore.setState(previous));
  });

  it.each(SUPPORTED_LANGUAGES)("defines every pool label in %s", (locale) => {
    const keys = Object.keys(i18n.getResourceBundle("en", "translation")).filter((key) => key.startsWith("dashboard.pool."));
    const labels = i18n.getResourceBundle(locale, "translation");
    for (const key of keys) {
      expect(labels[key], key).toEqual(expect.any(String));
    }
  });

  it("links automatic Grok progress separately from manual sign-in", () => {
    const props = { ...pool, grokRenewingAccounts: 2, grokRetryAccounts: 3 };
    const view = renderWithProviders(<PoolSummary pool={props} />);
    expectCount("Grok reauthentication required", "1");
    for (const [label, issue, count] of [["Grok: renewing access", "renewing", "2"], ["Grok: waiting to retry", "retry", "3"]]) {
      expectCount(label, count);
      expect(screen.getByRole("link", { name: label })).toHaveAttribute("href", `/accounts?provider=grok&issue=${issue}`);
    }
    view.unmount();
    useAuthStore.setState({ permissions: ["accounts:read:all"] });
    renderWithProviders(<PoolSummary pool={props} />);
    expect(screen.queryByRole("link", { name: /Grok/ })).toBeNull();
  });

  it("shows the most recent Grok quota evidence only to the operator", () => {
    const grokQuotas = { total: 4, accounts: [{
      reference: "abcdef12", plan: "SuperGrok Heavy", previousPlan: "SuperGrok",
      usagePercent: 0, usedPercent: 100, periodEnd: "2027-01-08", billingPeriodEnd: null,
      observedAt: "2027-01-01T10:00:00Z", partial: false, failedWindows: [],
    }] };
    const view = renderWithProviders(<PoolSummary pool={{ ...pool, grokQuotas }} />);
    expect(screen.getByText(/abcdef12/)).toBeVisible();
    expect(screen.getByText("SuperGrok → SuperGrok Heavy")).toBeVisible();
    expect(screen.getByText("Remaining: 100%")).toBeVisible();
    expect(screen.getByText("Remaining: 0%")).toBeVisible();
    expect(screen.getByRole("link", { name: "All Grok accounts" })).toHaveAttribute("href", "/accounts?provider=grok");
    view.unmount();
    useAuthStore.setState({ user: createSessionUser({ role: { id: "custom", slug: "custom", name: "Custom", kind: "custom" } }) });
    renderWithProviders(<PoolSummary pool={{ ...pool, grokQuotas }} />);
    expect(screen.queryByText(/abcdef12|SuperGrok/)).toBeNull();
    expect(screen.queryByRole("link", { name: "All Grok accounts" })).toBeNull();
  });

  it("shows affected Grok models separately and opens the full provider list", () => {
    const grokUnsupportedModels = ["grok/alpha", "grok/local-name"];
    renderWithProviders(<PoolSummary pool={{ ...pool, grokUnsupportedModels }} />);
    expect(screen.getByRole("heading", { name: "Grok models without a supporting account: 2" })).toBeVisible();
    for (const id of grokUnsupportedModels) expect(screen.getByText(id)).toBeVisible();
    expect(screen.getByRole("link", { name: "Review Grok accounts" })).toHaveAttribute("href", "/accounts?provider=grok");
    expectCount("Total accounts", "224");
    expectCount("Grok reauthentication required", "1");
  });

  it.each([{ grokUnsupportedModels: undefined }, { grokUnsupportedModels: [] }])("omits the Grok warning for %j", ({ grokUnsupportedModels }) => {
    renderWithProviders(<PoolSummary pool={{ ...pool, grokUnsupportedModels }} />);
    expect(screen.queryByText(/Grok models without/)).toBeNull();
    expect(screen.queryByRole("link", { name: "Review Grok accounts" })).toBeNull();
  });

  it.each([
    ["custom", ADMIN_PERMISSIONS],
    ["preset", ["accounts:read:all", "conversations:read:all"]],
    ["preset", ["accounts:read:all", "accounts:write:own", "conversations:read:all"]],
    ["preset", ["accounts:read:all", "accounts:write:all", "conversations:read:own"]],
    ["preset", ["accounts:read:own", "accounts:write:all", "conversations:read:all"]],
  ] as const)("hides cached Grok gaps from restricted readers: %s %j", (kind, permissions) => {
    useAuthStore.setState({ permissions: [...permissions], user: kind === "custom" ? createSessionUser({
      role: { id: "custom", slug: "custom", name: "Custom", kind },
    }) : null });
    renderWithProviders(<PoolSummary pool={{ ...pool, grokUnsupportedModels: ["grok/hidden"] }} />);
    expect(screen.queryByText("grok/hidden")).toBeNull();
    expect(screen.queryByRole("link", { name: "Review Grok accounts" })).toBeNull();
  });

  it("shows the Codex split and links pool counts independently of console history", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);
    expect(screen.getByRole("heading", { name: /ChatGPT \/ Codex/ })).toBeVisible();
    expectCount("Unavailable for routing", "29");
    expect(screen.getByText(/184 active.*11.*195/)).toBeVisible();
    for (const [label, group] of [["Total accounts", "total"], ["Active", "active"],
      ["Eligible for routing", "routable"], ["Unavailable for routing", "unavailable"],
      ["Still eligible for routing", "reauthRoutable"], ["Unavailable until sign-in", "reauthUnavailable"]]) {
      expect(screen.getByRole("link", { name: label })).toHaveAttribute("href", `/accounts?provider=codex&availability=${group}`);
    }
  });

  it("explains overlap in availability and shows recovery for current accounts", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);

    expect(screen.getByRole("region", { name: "Pool status" })).toBeInTheDocument();
    expectCount("Total accounts", "224");
    expectCount("Active", "184");
    expectCount("Eligible for routing", "195");
    expectCount("Rate-limited accounts", "26");
    expectCount("Reauthentication required", "14");
    expectCount("Still eligible for routing", "11");
    expectCount("Unavailable until sign-in", "3");
    expectCount("Automatic sign-in pending", "1");
    expectCount("Running", "0");
    expectCount("Queued", "0");
    expectCount("Waiting to retry", "1");
    expectCount("Automatic sign-in stopped", "11");
    expectCount("Sign-in credentials missing", "2");
    expectCount("Email code needed", "3");
    expect(screen.getByRole("link", { name: "Email code needed" })).toHaveAttribute("href", "/accounts?autologin=1&group=email");
    expectCount("Blocked by sign-in provider", "2");
    expectCount("Grok reauthentication required", "1");
    expectCount("Subscription expired", "1");
    expectCount("5h credits", "450");
    expectCount("7d credits", "15.12K");
    expectCount("30d credits", "2.27K");
    expect(screen.getByRole("link", { name: "Open accounts" })).toHaveAttribute("href", "/accounts");
    expect(screen.getByRole("link", { name: "Open automatic sign-in" })).toHaveAttribute("href", "/accounts?autologin=1");
    expect(screen.queryByText("67")).not.toBeInTheDocument();
  });

  it("links current issue counts to their provider and restricts privileged drill-downs", () => {
    const previous = useAuthStore.getState();
    useAuthStore.setState({ initialized: true, authenticated: true, role: "admin", user: null, permissions: ADMIN_PERMISSIONS });
    const view = renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);
    try {
      for (const [label, provider, issue] of [
        ["Reauthentication required", "codex", "reauth"],
        ["Rate-limited accounts", "codex", "limited"],
        ["Subscription expired", "codex", "expired"],
        ["Grok reauthentication required", "grok", "reauth"],
      ]) {
        expect(screen.getByText(label).closest("a")).toHaveAttribute("href", `/accounts?provider=${provider}&issue=${issue}`);
      }
      view.unmount();
      useAuthStore.setState({ permissions: ["accounts:read:all"] });
      const limited = renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);
      expect(screen.getByText("Grok reauthentication required").closest("a")).toBeNull();
      expect(screen.getByText("Rate-limited accounts").closest("a")).toBeNull();
      expect(screen.getByText("Email code needed").closest("a")).toBeNull();
      expect(screen.getByText("Unavailable for routing").closest("a")).toBeNull();
      expect(screen.queryByRole("link", { name: "Open automatic sign-in" })).toBeNull();
      limited.unmount();
      useAuthStore.setState({ permissions: ["dashboard:read:all"] });
      const dashboardOnly = renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);
      expect(screen.queryByRole("link")).toBeNull();
      dashboardOnly.unmount();
    } finally {
      view.unmount();
      useAuthStore.setState(previous);
    }
  });

  it("keeps Codex groups but hides preset-admin actions from custom roles with write grants", () => {
    useAuthStore.setState({ user: createSessionUser({ role: { id: "custom", slug: "custom", name: "Custom", kind: "custom" } }) });
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown }} />);
    expect(screen.getByRole("link", { name: "Eligible for routing" })).toBeVisible();
    for (const name of ["Open automatic sign-in", "Email code needed", "Grok reauthentication required"]) {
      expect(screen.queryByRole("link", { name })).toBeNull();
    }
  });

  it("shows the measured stop breakdown independently of live email challenges", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown, autologinStoppedReasons: {
      email_code: 2, account_blocked: 2, no_reason: 6, ambiguous_identity: 1,
    } }} />);
    expectCount("Automatic sign-in stopped", "11");
    expectCount("Email verification required", "2");
    expectCount("Provider reported an account block", "2");
    expectCount("No reason saved", "6");
    expectCount("Multiple matching records", "1");
    expectCount("Email code needed", "3");
  });

  it("does not render a partial or unrecognized set of reasons as a reconciled total", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, autologinStoppedReasons: { no_reason: 4, unknown: 7 } }} />);
    expectCount("Automatic sign-in stopped", "11");
    expect(screen.queryByText("No reason saved")).not.toBeInTheDocument();
    expect(screen.queryByText("unknown")).not.toBeInTheDocument();
  });

  it("expands a separate console breakdown and computes other records from the total", async () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown, activeAccounts: 187, routableAccounts: 198,
      rateLimitedAccounts: 23, autologinAttentionAccounts: 66, autologinNeedsActionAccounts: 50, autologinErrorAccounts: 16,
      autologinPendingAccounts: 6, autologinStoppedAccounts: 6, autologinRunningAccounts: 2, autologinQueuedAccounts: 3,
    }} />);

    expectCount("Running", "2");
    expectCount("Queued", "3");
    expectCount("Waiting to retry", "1");
    expectCount("Active", "187");
    expectCount("Eligible for routing", "198");
    const trigger = await openRecords();
    expectCount("Automatic sign-in problems", "66");
    expectCount("Action required", "50");
    expectCount("Automatic sign-in errors", "16");
    expectCount("On accounts that need to sign in again", "11");
    expectCount("On active accounts", "44");
    expectCount("On rate-limited accounts", "7");
    expectCount("Other records", "4");
    await userEvent.keyboard(" ");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it.each([
    ["connector", /check the external connector/i],
    ["read_error", /could not read automatic sign-in data/i],
  ] as const)("keeps routing and actions when coverage is %s even with leftover counts", (autologinCoverage, message) => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown, autologinCoverage }} />);
    expect(screen.getByText(message)).toBeInTheDocument();
    expectCount("Reauthentication required", "14");
    expectCount("Still eligible for routing", "11");
    expectCount("Unavailable until sign-in", "3");
    expectCount("Grok reauthentication required", "1");
    expect(screen.getByRole("link", { name: "Open automatic sign-in" })).toBeInTheDocument();
    for (const label of ["Automatic sign-in stopped", "Sign-in credentials missing", "Running", "Email code needed",
      "Automatic sign-in records", "Ready for automatic sign-in", "Automatic sign-in pending"]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  });

  it.each([undefined, 1, 3])("rejects incomplete or inconsistent recovery with missing=%s but retains history", async (missing) => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown, missingSigninCredentialsAccounts: missing }} />);
    expect(screen.getByText(/automatic sign-in details are incomplete/i)).toBeInTheDocument();
    expectCount("Reauthentication required", "14");
    expect(screen.queryByText("Automatic sign-in stopped")).not.toBeInTheDocument();
    expect(screen.queryByText("Waiting to retry")).not.toBeInTheDocument();
    expect(screen.queryByText("Email code needed")).not.toBeInTheDocument();
    await openRecords();
    expectCount("Automatic sign-in problems", "67");
  });

  it.each([0, 18])("does not present legacy placeholder zeros as measurements for %i current accounts", (reauth) => {
    renderWithProviders(<PoolSummary pool={{ ...pool, reauthRequiredAccounts: reauth,
      autologinStoppedAccounts: 0, autologinPendingAccounts: 0, missingSigninCredentialsAccounts: 0,
      autologinAttentionAccounts: 0, autologinNeedsActionAccounts: 0, autologinErrorAccounts: 0,
    }} />);
    expectCount("Reauthentication required", String(reauth));
    expect(screen.getByText(/automatic sign-in details are incomplete/i)).toBeInTheDocument();
    expect(screen.queryByText("Sign-in credentials missing")).not.toBeInTheDocument();
    expect(screen.queryByText("Automatic sign-in records")).not.toBeInTheDocument();
  });

  it.each(["measured", undefined] as const)("shows zero measurements with %s coverage and an empty stop map", async (coverage) => {
    renderWithProviders(<PoolSummary pool={{ ...pool, reauthRequiredAccounts: 0, autologinCoverage: coverage,
      autologinStoppedReasons: {}, autologinStoppedAccounts: 0, autologinPendingAccounts: 0,
      missingSigninCredentialsAccounts: 0, autologinAttentionAccounts: 0, autologinNeedsActionAccounts: 0, autologinErrorAccounts: 0,
    }} />);
    expectCount("Ready for automatic sign-in", "0");
    expectCount("Sign-in credentials missing", "0");
    await openRecords();
    expectCount("Automatic sign-in problems", "0");
  });

  it("withholds contradictory routing numbers but keeps the recovery details", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, ...breakdown, reauthRoutableAccounts: 15 }} />);
    expect(screen.getByText(/Availability counts are inconsistent/)).toBeVisible();
    expect(screen.queryByText("Unavailable until sign-in")).toBeNull();
    expect(screen.queryByText("Eligible for routing")).toBeNull();
    expectCount("Reauthentication required", "14");
    expectCount("Automatic sign-in stopped", "11");
  });

  it("keeps valid recovery even when console totals disagree", () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, autologinAttentionAccounts: 7 }} />);
    expectCount("Automatic sign-in stopped", "11");
    expect(screen.queryByText("Automatic sign-in records")).not.toBeInTheDocument();
  });

  it("keeps old API totals without inventing missing breakdowns", async () => {
    renderWithProviders(<PoolSummary pool={pool} />);

    expectCount("Reauthentication required", "14");
    expectCount("Automatic sign-in pending", "1");
    expectCount("Ready for automatic sign-in", "0");
    expect(screen.queryByText("Still eligible for routing")).not.toBeInTheDocument();
    expect(screen.queryByText("Rate-limited accounts")).not.toBeInTheDocument();
    expect(screen.queryByText("Waiting to retry")).not.toBeInTheDocument();
    await openRecords();
    expectCount("Automatic sign-in problems", "67");
    expect(screen.queryByText("Other records")).not.toBeInTheDocument();
  });

  it("shows a measured zero and keeps console-only alerts out of current account attention", async () => {
    renderWithProviders(<PoolSummary pool={{ ...pool, reauthRequiredAccounts: 0, rateLimitedAccounts: 0,
      autologinPendingAccounts: 0, autologinStoppedAccounts: 0, missingSigninCredentialsAccounts: 0,
      grokReauthRequiredAccounts: 0, expiredSubscriptionAccounts: 0, autologinAttentionActiveRecords: 0,
    }} />);

    expectCount("Rate-limited accounts", "0");
    const attention = screen.getByRole("heading", { name: "Needs attention" }).closest("section")!;
    expect(attention).not.toHaveClass("border-amber-500/35");
    expect(within(attention).queryByText("67")).not.toBeInTheDocument();
    await openRecords();
    expectCount("On active accounts", "0");
    expect(screen.queryByText("Other records")).not.toBeInTheDocument();
  });
});
