// @vitest-environment jsdom
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { GrokQuotaObservation } from "@/features/provider-accounts/schemas";
import { renderWithProviders } from "@/test/utils";
import { formatDateTimeInline } from "@/utils/formatters";

import { GrokQuotaDetails } from "./grok-quota-details";

const evidence: GrokQuotaObservation = {
  plan: "SuperGrok",
  usagePercent: 110,
  usedPercent: null,
  periodEnd: "2027-01-03T23:15:00-03:00",
  billingPeriodEnd: "2027-02-29",
  observedAt: "2027-01-02T10:00:00Z",
  weeklyObservedAt: "2027-01-01T10:00:00Z",
  failedWindows: ["weekly"],
  partial: true,
};

describe("Grok quota details", () => {
  it("keeps independent times, localizes explicit offsets and distinguishes exhaustion from missing data", () => {
    renderWithProviders(<GrokQuotaDetails billing={evidence} />);
    const weekly = within(screen.getByTestId("grok-quota-weekly"));
    expect(weekly.getByText("Remaining: 0%")).toBeVisible();
    expect(weekly.getByText("Used: 110%")).toBeVisible();
    expect(weekly.getByText(formatDateTimeInline(evidence.periodEnd))).toHaveAttribute("datetime", evidence.periodEnd);
    expect(weekly.getByText(formatDateTimeInline(evidence.weeklyObservedAt))).toBeVisible();
    expect(weekly.getByText("Last saved value")).toBeVisible();
    const monthly = within(screen.getByTestId("grok-quota-monthly"));
    expect(monthly.getByText("No data")).toBeVisible();
    expect(monthly.getByText(formatDateTimeInline(evidence.observedAt))).toBeVisible();
    expect(monthly.queryByText(/2027-02-29|Remaining|Last saved value/)).toBeNull();
  });

  it("marks both historical windows and never turns negative usage into extra quota", () => {
    renderWithProviders(<GrokQuotaDetails billing={{ ...evidence, historical: true, usagePercent: -1, periodEnd: "private-period", usedPercent: 4 }} />);
    const weekly = within(screen.getByTestId("grok-quota-weekly"));
    expect(weekly.getByText("No data")).toBeVisible();
    expect(weekly.queryByText(/Remaining|private-period/)).toBeNull();
    expect(weekly.getByText("Refresh failed")).toBeVisible();
    const monthly = within(screen.getByTestId("grok-quota-monthly"));
    expect(monthly.getByText("Last saved value")).toBeVisible();
    expect(monthly.getByText("Remaining: 96%")).toBeVisible();
  });
});
