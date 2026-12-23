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
    expect(screen.getByText("Reauthentication required")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText("Subscription expired")).toBeInTheDocument();
    expect(screen.getByText("1")).toBeInTheDocument();
    expect(screen.getByText("5h credits")).toBeInTheDocument();
    expect(screen.getByText("450")).toBeInTheDocument();
    expect(screen.getByText("7d credits")).toBeInTheDocument();
    expect(screen.getByText("15.12K")).toBeInTheDocument();
    expect(screen.getByText("30d credits")).toBeInTheDocument();
    expect(screen.getByText("2.27K")).toBeInTheDocument();
  });
});
