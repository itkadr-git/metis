// @vitest-environment jsdom
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PoolSummary } from "@/features/dashboard/components/pool-summary";
import { renderWithProviders } from "@/test/utils";

const pool = {
  totalAccounts: 9,
  activeAccounts: 4,
  routableAccounts: 5,
  reauthRequiredAccounts: 2,
  autologinReadyAccounts: 1,
  autologinPendingAccounts: 0,
  autologinStoppedAccounts: 0,
  autologinAttentionAccounts: 66,
  autologinNeedsActionAccounts: 50,
  autologinErrorAccounts: 16,
  missingSigninCredentialsAccounts: 1,
  grokReauthRequiredAccounts: 1,
  expiredSubscriptionAccounts: 1,
  capacityCreditsPrimary: 450,
  capacityCreditsSecondary: 15_120,
  capacityCreditsMonthly: 2_268,
};

describe("PoolSummary", () => {
  it("renders account, attention and per-window capacity values", () => {
    renderWithProviders(<PoolSummary pool={pool} />);

    expect(screen.getByRole("region", { name: "Pool status" })).toBeInTheDocument();
    expect(screen.getByText("Total accounts", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("9")).toBeInTheDocument();
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.getByText("Eligible for routing")).toBeInTheDocument();
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText("Automatic sign-in problems")).toBeInTheDocument();
    expect(screen.getByText("66")).toBeInTheDocument();
    expect(screen.getByText("Action required")).toBeInTheDocument();
    expect(screen.getByText("50")).toBeInTheDocument();
    expect(screen.getByText("Automatic sign-in errors")).toBeInTheDocument();
    expect(screen.getByText("16")).toBeInTheDocument();
    expect(screen.getByText("Reauthentication required")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText("Ready for automatic sign-in")).toBeInTheDocument();
    expect(screen.getByText("Sign-in credentials missing")).toBeInTheDocument();
    expect(screen.getByText("Grok reauthentication required")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open accounts" })).toHaveAttribute("href", "/accounts");
    expect(screen.getByRole("link", { name: "Open automatic sign-in" })).toHaveAttribute("href", "/accounts?autologin=1");
    expect(screen.getByText("Subscription expired")).toBeInTheDocument();
    expect(screen.getByText("Subscription expired").nextElementSibling).toHaveTextContent("1");
    expect(screen.getByText("5h credits")).toBeInTheDocument();
    expect(screen.getByText("450")).toBeInTheDocument();
    expect(screen.getByText("7d credits")).toBeInTheDocument();
    expect(screen.getByText("15.12K")).toBeInTheDocument();
    expect(screen.getByText("30d credits")).toBeInTheDocument();
    expect(screen.getByText("2.27K")).toBeInTheDocument();
  });
});
