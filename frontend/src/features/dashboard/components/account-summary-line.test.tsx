import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AccountSummaryLine } from "@/features/dashboard/components/account-summary-line";
import { createAccountSummary } from "@/test/mocks/factories";

const pool = { totalAccounts: 224, activeAccounts: 184, routableAccounts: 195, reauthRequiredAccounts: 14, reauthRoutableAccounts: 11 };
const summary = () => screen.getByTestId("dashboard-account-summary-line");

describe("AccountSummaryLine", () => {
  it("reconciles all 224 accounts including usable sign-in warnings with the pool", () => {
    const accounts = Array.from({ length: 224 }, (_, i) => createAccountSummary({
      accountId: `acc-${i}`, status: i < 184 ? "active" : i < 198 ? "reauth_required" : "rate_limited",
    }));
    render(<AccountSummaryLine accounts={accounts} pool={pool} />);
    expect(summary()).toHaveTextContent(/224.*registered.*184.*active.*195.*eligible.*29.*unavailable/);
    expect(summary()).not.toHaveTextContent("40 unavailable");
  });

  it.each([[3, 1, 2], [2, 2, 0], [0, 0, 0]])("reconciles %i registered accounts", (total, active, unavailable) => {
    const accounts = Array.from({ length: total }, (_, i) => createAccountSummary({
      accountId: `acc-${i}`, status: i < active ? "active" : i === active ? "paused" : "rate_limited",
    }));
    render(<AccountSummaryLine accounts={accounts} pool={{
      totalAccounts: total, activeAccounts: active, routableAccounts: active, reauthRequiredAccounts: 0,
    }} />);
    expect(summary()).toHaveTextContent(`${total} registered`);
    expect(summary()).toHaveTextContent(`${active} active`);
    expect(summary()).toHaveTextContent(`${unavailable} unavailable`);
  });

  it("keeps stored active counts when the quota badge differs and does not infer unavailable on old data", () => {
    const accounts = [createAccountSummary({ status: "quota_exceeded", storedStatus: "active" }),
      createAccountSummary({ status: "reauth_required" })];
    render(<AccountSummaryLine accounts={accounts} />);
    expect(summary()).toHaveTextContent(/2.*registered.*1.*active/);
    expect(summary()).not.toHaveTextContent(/eligible|unavailable/);
  });

  it.each([{ routableAccounts: 225 }, { routableAccounts: 183 }, { reauthRoutableAccounts: 12 }])(
    "does not project contradictory eligibility from %j", (overrides) => {
      render(<AccountSummaryLine accounts={[]} pool={{ ...pool, ...overrides }} />);
      expect(summary()).toHaveTextContent(/224.*registered.*184.*active/);
      expect(summary()).not.toHaveTextContent(/eligible|unavailable/);
    },
  );
});
