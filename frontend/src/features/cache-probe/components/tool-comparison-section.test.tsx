import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { CacheIsolationProbeSection } from "@/features/cache-probe/components/cache-isolation-probe-section";
import { CACHE_PROBE_QUERY_KEY } from "@/features/cache-probe/hooks/use-cache-isolation-probe";
import type { CacheProbePlan, ToolComparisonRun } from "@/features/cache-probe/schemas";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

const PLAN_PATH = "/api/diagnostics/cache-isolation-probe";
const COMPARISON_PATH = `${PLAN_PATH}/tool-comparison`;
const plan: CacheProbePlan = {
  model: "gpt-probe",
  seedAccount: { accountId: "seed-1", label: "Seed One" },
  availableOtherAccounts: [{ accountId: "other-1", label: "Other" }],
  seedRepetitions: 3,
  totalCalls: 4,
  estimatedInputTokensPerCall: 1_000,
  estimatedTotalInputTokens: 4_000,
  maxSeedRepetitions: 5,
  maxOtherAccounts: 5,
  pressure: {
    underPressure: false,
    selectableAccountCount: 2,
    eligibleAccountCount: 2,
    pressuredAccountCount: 0,
  },
  toolComparison: { totalCalls: 8, estimatedTotalInputTokens: 8_000, comparisonsPerSeries: 2 },
};

const run: ToolComparisonRun = {
  runId: "comparison-1",
  model: "gpt-probe",
  startedAt: "2026-09-11T00:00:00Z",
  completedAt: "2026-09-11T00:01:00Z",
  totalCalls: 7,
  stoppedReason: "call_failed",
  series: [
    { change: "changed", attempted: 2, measured: 1, inputTokens: 1_000, cachedTokens: 0, cacheHitRatio: 0 },
    { change: "unchanged", attempted: 2, measured: 2, inputTokens: 5_000, cachedTokens: 800, cacheHitRatio: 0.16 },
    { change: "reordered", attempted: 1, measured: 0, cacheHitRatio: null },
  ],
};

function mockPlan(value = plan) {
  const getPlan = vi.fn(() => HttpResponse.json(value));
  server.use(http.get(PLAN_PATH, getPlan));
  return getPlan;
}

const comparisonButton = () => screen.getByTestId("cache-tool-comparison-run");
const isolationButton = () => screen.getByRole("button", { name: "Run probe" });
const confirmButton = () => within(screen.getByRole("alertdialog")).getByRole("button", { name: "Spend quota and run" });

describe("Codex tool comparison in Settings", () => {
  it("keeps the isolation probe available when the old server omits toolComparison", async () => {
    const getPlan = mockPlan({ ...plan, toolComparison: undefined });
    renderWithProviders(<CacheIsolationProbeSection />);

    expect(await screen.findByRole("button", { name: "Run probe" })).toBeEnabled();
    expect(screen.queryByTestId("cache-tool-comparison")).not.toBeInTheDocument();
    expect(getPlan).toHaveBeenCalledTimes(1);
  });

  it("shows one shared plan, spends nothing on cancel, and sends exactly one confirmed request", async () => {
    const getPlan = mockPlan();
    const user = userEvent.setup();
    const postComparison = vi.fn();
    let releaseResponse = () => {};
    const responseGate = new Promise<void>((resolve) => { releaseResponse = resolve; });
    server.use(http.post(COMPARISON_PATH, async ({ request }) => {
      postComparison(await request.json());
      await responseGate;
      return HttpResponse.json(run);
    }));
    renderWithProviders(<CacheIsolationProbeSection />);

    await screen.findByRole("button", { name: "Compare tool cache" });
    expect(getPlan).toHaveBeenCalledTimes(1);
    expect(postComparison).not.toHaveBeenCalled();
    await user.click(comparisonButton());
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("Up to 8 calls, about 8,000 input tokens");
    expect(dialog).toHaveTextContent("Model: gpt-probe · Account: Seed One");
    expect(dialog).toHaveTextContent("uses Codex quota");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(postComparison).not.toHaveBeenCalled();

    await user.click(comparisonButton());
    try {
      await user.dblClick(confirmButton());
      await waitFor(() => expect(postComparison).toHaveBeenCalledTimes(1));
      expect(postComparison).toHaveBeenCalledWith({ confirm: true, expectedAccountId: "seed-1", expectedModel: "gpt-probe" });
      expect(comparisonButton()).toBeDisabled();
      expect(isolationButton()).toBeDisabled();
    } finally {
      releaseResponse();
    }

    const result = await screen.findByTestId("cache-tool-comparison-result");
    expect(getPlan).toHaveBeenCalledTimes(2);
    expect(postComparison).toHaveBeenCalledTimes(1);
    expect(result).toHaveTextContent("Comparison stopped: a call failed.");
    expect(result).toHaveTextContent("7 (including warmups)");
    expect(result).toHaveTextContent("too few to draw conclusions");
    expect(within(result).getAllByRole("row")).toHaveLength(4);
    const control = within(result).getByTestId("cache-tool-comparison-unchanged");
    expect(control).toHaveTextContent("Control (exact repeat)");
    expect(control).toHaveTextContent("16%");
    expect(control).toHaveTextContent("2 / 2");
    expect(control).toHaveTextContent("800 / 5,000");
    const reordered = within(result).getByTestId("cache-tool-comparison-reordered");
    expect(reordered).toHaveTextContent("Fields reordered");
    expect(reordered).toHaveTextContent("0 / 1");
    expect(within(reordered).getAllByText("No data")).toHaveLength(2);
    const changed = within(result).getByTestId("cache-tool-comparison-changed");
    expect(changed).toHaveTextContent("Content changed");
    expect(changed).toHaveTextContent("1 / 2");
    expect(changed).toHaveTextContent("0%");
    expect(changed).toHaveTextContent("0 / 1,000");
  });

  it("requires a fresh confirmation if the shared plan changes while the dialog is open", async () => {
    mockPlan();
    const postComparison = vi.fn(() => HttpResponse.json(run));
    server.use(http.post(COMPARISON_PATH, postComparison));
    const user = userEvent.setup();
    const { queryClient } = renderWithProviders(<CacheIsolationProbeSection />);

    await user.click(await screen.findByTestId("cache-tool-comparison-run"));
    act(() => {
      queryClient.setQueryData(CACHE_PROBE_QUERY_KEY, {
        ...plan, model: "gpt-replacement", seedAccount: { accountId: "seed-2", label: "Seed Two" },
      });
    });

    const dialog = screen.getByRole("alertdialog");
    expect(await within(dialog).findByText(/The plan changed/)).toBeInTheDocument();
    expect(dialog).toHaveTextContent("Account: Seed One");
    expect(dialog).not.toHaveTextContent("Seed Two");
    expect(confirmButton()).toBeDisabled();
    await user.click(confirmButton());
    expect(postComparison).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await user.click(comparisonButton());
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Model: gpt-replacement · Account: Seed Two");
    expect(confirmButton()).toBeEnabled();
  });

  it("blocks both launch buttons under pressure and when Settings disables diagnostics", async () => {
    const user = userEvent.setup();
    mockPlan({ ...plan, pressure: { ...plan.pressure, underPressure: true } });
    const { queryClient, rerender } = renderWithProviders(<CacheIsolationProbeSection />);

    expect(await screen.findByTestId("cache-tool-comparison-run")).toBeDisabled();
    expect(isolationButton()).toBeDisabled();
    act(() => { queryClient.setQueryData(CACHE_PROBE_QUERY_KEY, plan); });
    await waitFor(() => expect(comparisonButton()).toBeEnabled());
    await user.click(comparisonButton());
    rerender(<CacheIsolationProbeSection disabled />);
    expect(confirmButton()).toBeDisabled();
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel" }));
    expect(comparisonButton()).toBeDisabled();
    expect(isolationButton()).toBeDisabled();
  });

  it("blocks comparison during an isolation run and uses the separate isolation endpoint", async () => {
    mockPlan();
    const user = userEvent.setup();
    const isolationPost = vi.fn();
    let releaseResponse = () => {};
    const responseGate = new Promise<void>((resolve) => { releaseResponse = resolve; });
    server.use(http.post(`${PLAN_PATH}/run`, async ({ request }) => {
      isolationPost(await request.json());
      await responseGate;
      return HttpResponse.json({ error: { code: "probe_failed", message: "Probe failed" } }, { status: 409 });
    }));
    renderWithProviders(<CacheIsolationProbeSection />);
    await user.click(await screen.findByRole("button", { name: "Run probe" }));
    try {
      await user.click(confirmButton());
      await waitFor(() => expect(comparisonButton()).toBeDisabled());
      await waitFor(() => expect(isolationPost).toHaveBeenCalledWith({ confirm: true, seedRepetitions: 3, otherAccountCount: 4 }));
    } finally {
      releaseResponse();
    }
    await waitFor(() => expect(comparisonButton()).toBeEnabled());
  });

  it("clears the previous result on a new attempt and refreshes the plan on failure without retrying", async () => {
    const getPlan = mockPlan();
    const user = userEvent.setup();
    let releaseResponse = () => {};
    const responseGate = new Promise<void>((resolve) => { releaseResponse = resolve; });
    const send = vi.fn()
      .mockImplementationOnce(() => HttpResponse.json(run))
      .mockImplementation(async () => {
        await responseGate;
        return HttpResponse.json({ error: { code: "plan_changed", message: "Plan changed" } }, { status: 409 });
      });
    server.use(http.post(COMPARISON_PATH, () => send()));
    renderWithProviders(<CacheIsolationProbeSection />);

    await user.click(await screen.findByTestId("cache-tool-comparison-run"));
    await user.click(confirmButton());
    await screen.findByTestId("cache-tool-comparison-result");
    await user.click(comparisonButton());
    try {
      await user.click(confirmButton());
      await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
      expect(screen.queryByTestId("cache-tool-comparison-result")).not.toBeInTheDocument();
    } finally {
      releaseResponse();
    }
    expect(await screen.findByText(/Could not get the comparison result/)).toBeInTheDocument();
    expect(getPlan).toHaveBeenCalledTimes(3);
    expect(send).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId("cache-tool-comparison-result")).not.toBeInTheDocument();
  });
});
