import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const toastSuccess = vi.fn();
const toastError = vi.fn();

vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}));

const COPILOT_START_PATH = "/api/provider-accounts/copilot/auth/start";
const COPILOT_POLL_PATH = "/api/provider-accounts/copilot/auth/poll";
const CURSOR_ONBOARD_PATH = "/api/provider-accounts/cursor/onboard";
const GENERIC_ONBOARD_PATH = "/api/provider-accounts/onboard";
const VERIFICATION_URL = "https://github.com/login/device";
const USER_CODE = "ABCD-1234";
const BASE_INTERVAL_SECONDS = 5;
const LIFETIME_SECONDS = 600;
const ACCOUNT_KEY = "copilot-acct-1";

type PollAnswer = Record<string, unknown>;

function createCopilotStore(initialAccounts: ReturnType<typeof createProviderAccount>[] = []) {
  const state = {
    accounts: [...initialAccounts],
    listRequests: 0,
    startRequests: 0,
    startBodies: [] as Record<string, unknown>[],
    pollRequests: [] as string[],
    pollQueue: [] as PollAnswer[],
    cursorBodies: [] as Record<string, unknown>[],
    genericBodies: [] as Record<string, unknown>[],
  };

  const handlers = [
    http.get("/api/provider-accounts", () => {
      state.listRequests += 1;
      return HttpResponse.json({ accounts: state.accounts });
    }),
    http.post(COPILOT_START_PATH, async ({ request }) => {
      state.startRequests += 1;
      state.startBodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        flowId: `flow-${state.startRequests}`,
        verificationUrl: VERIFICATION_URL,
        userCode: USER_CODE,
        intervalSeconds: BASE_INTERVAL_SECONDS,
        expiresInSeconds: LIFETIME_SECONDS,
      });
    }),
    http.post(COPILOT_POLL_PATH, async ({ request }) => {
      const body = (await request.json()) as { flowId?: string };
      state.pollRequests.push(body.flowId ?? "");
      const next = state.pollQueue.shift() ?? {
        status: "pending",
        intervalSeconds: BASE_INTERVAL_SECONDS,
        expiresInSeconds: LIFETIME_SECONDS - 1,
      };
      if (next.status === "success") {
        state.accounts = [
          ...state.accounts,
          createProviderAccount({
            provider: "github_copilot",
            accountKey: ACCOUNT_KEY,
            displayName: "Copilot device",
          }),
        ];
      }
      return HttpResponse.json(next);
    }),
    http.post(CURSOR_ONBOARD_PATH, async ({ request }) => {
      state.cursorBodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        account: createProviderAccount({ provider: "cursor", accountKey: "cursor-x" }),
        created: true,
        previousState: null,
        usage: { planUsage: {}, spendLimitUsage: null },
      });
    }),
    http.post(GENERIC_ONBOARD_PATH, async ({ request }) => {
      state.genericBodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        account: createProviderAccount(),
        created: true,
        previousState: null,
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

function flushTimers(ms = 0) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function openCopilotBranch(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByTestId("provider-accounts-add"));
  const dialog = screen.getByRole("dialog");
  await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
  await user.click(await screen.findByRole("option", { name: "GitHub Copilot" }));
  return dialog;
}

async function startCopilotFlow(user: ReturnType<typeof userEvent.setup>, accountKey = ACCOUNT_KEY) {
  const dialog = await openCopilotBranch(user);
  await user.type(within(dialog).getByLabelText("Account key"), accountKey);
  await user.click(within(dialog).getByTestId("copilot-device-start"));
  await flushTimers();
  return dialog;
}

describe("ProviderAccountsSection Copilot device onboarding", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    useAuthStore.setState({
      initialized: true,
      authenticated: true,
      role: "admin",
      permissions: ADMIN_PERMISSIONS,
      canWrite: true,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    server.resetHandlers();
  });

  it("collects only the account key and starts the flow with an explicit action", async () => {
    const { state, handlers } = createCopilotStore();
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    const dialog = await openCopilotBranch(user);

    // The device branch replaces every token input.
    expect(within(dialog).queryByLabelText("Access token")).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Refresh token")).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("ID token (optional)")).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Email (optional)")).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Cursor user API key")).not.toBeInTheDocument();

    const start = within(dialog).getByTestId("copilot-device-start");
    expect(start).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Account key"), ACCOUNT_KEY);
    expect(start).toBeEnabled();
    await user.click(start);
    await flushTimers();

    expect(state.startBodies).toEqual([{ accountKey: ACCOUNT_KEY }]);
    expect(state.genericBodies).toHaveLength(0);
    expect(state.cursorBodies).toHaveLength(0);
    expect(screen.getByTestId("copilot-device-user-code")).toHaveTextContent(USER_CODE);
    expect(screen.getByTestId("copilot-device-verification-url")).toHaveTextContent(VERIFICATION_URL);
    const link = screen.getByRole("link", { name: "Open page" });
    expect(link).toHaveAttribute("href", VERIFICATION_URL);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
    expect(screen.getByRole("dialog").textContent).toContain("10:00");

    // The first poll waits for the announced interval.
    expect(state.pollRequests).toEqual([]);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);
  });

  it("follows the announced poll interval and widens it on slow_down", async () => {
    const { state, handlers } = createCopilotStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS + 5 },
    );
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    // The widened interval (+5s) is honored: no third poll inside the old window.
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1", "flow-1"]);
    expect(screen.getByTestId("copilot-device-user-code")).toBeInTheDocument();
    expect(screen.queryByTestId("copilot-device-error")).not.toBeInTheDocument();
  });

  it("keeps polling when a transport failure answers retryable pending", async () => {
    const { state, handlers } = createCopilotStore();
    state.pollQueue.push(
      {
        status: "pending",
        intervalSeconds: BASE_INTERVAL_SECONDS,
        errorMessage: "The provider is temporarily unreachable.",
      },
      {
        status: "success",
        account: createProviderAccount({ provider: "github_copilot", accountKey: ACCOUNT_KEY }),
        created: true,
        previousState: null,
        sessionExpiresAt: "2026-12-20T15:00:00Z",
        sessionRefreshInSeconds: 600,
      },
    );
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    // The retryable transport note is shown, the flow stays pending and keeps polling.
    expect(screen.getByTestId("copilot-device-transport-hint")).toHaveTextContent(
      "The provider is temporarily unreachable.",
    );
    expect(screen.queryByTestId("copilot-device-error")).not.toBeInTheDocument();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);
    expect(await screen.findByTestId("copilot-device-success")).toBeInTheDocument();
    expect(screen.queryByTestId("copilot-device-transport-hint")).not.toBeInTheDocument();
  });

  it("shows the safe success result, refreshes the list, and resets after close", async () => {
    const { state, handlers } = createCopilotStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      {
        status: "success",
        account: createProviderAccount({ provider: "github_copilot", accountKey: ACCOUNT_KEY }),
        created: false,
        previousState: "active",
        sessionExpiresAt: "2026-12-20T15:00:00Z",
        sessionRefreshInSeconds: 600,
      },
    );
    server.use(...handlers);
    const listRequestsBefore = state.listRequests;
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.getByTestId("copilot-device-success")).toHaveTextContent(
      "GitHub Copilot account copilot-acct-1 was updated.",
    );
    expect(screen.getByTestId("copilot-device-session-expires")).not.toHaveTextContent("--");
    expect(screen.getByTestId("copilot-device-session-refresh")).toHaveTextContent("10:00");
    expect(toastSuccess).toHaveBeenCalledWith("Provider account credentials updated");
    expect(state.listRequests).toBeGreaterThan(listRequestsBefore);
    await waitFor(() => expect(screen.getByTestId("provider-account-row")).toBeInTheDocument());
    expect(screen.getByText(ACCOUNT_KEY)).toBeInTheDocument();

    // The opaque flow id is never rendered.
    expect(document.body.textContent).not.toContain("flow-1");

    // The result view stays until the operator closes it; reopening starts from the intro.
    await user.click(screen.getByTestId("copilot-device-close"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    const dialog = await openCopilotBranch(user);
    expect(within(dialog).getByTestId("copilot-device-start")).toBeInTheDocument();
    expect(within(dialog).queryByTestId("copilot-device-user-code")).not.toBeInTheDocument();
    expect(within(dialog).getByLabelText("Account key")).toHaveValue("");
  });

  it("stops on safe terminal outcomes, schedules nothing further, and can restart", async () => {
    const { state, handlers } = createCopilotStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      { status: "denied", errorMessage: "Device authorization was denied by the provider." },
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
    );
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.getByTestId("copilot-device-error")).toHaveTextContent(
      "Device authorization was denied by the provider.",
    );
    expect(screen.queryByTestId("copilot-device-user-code")).not.toBeInTheDocument();
    expect(toastError).not.toHaveBeenCalled();

    // A terminal flow schedules nothing further.
    await flushTimers(60_000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    // Restarting opens a fresh offer under the same account key.
    await user.click(screen.getByTestId("copilot-device-retry"));
    await flushTimers();
    expect(state.startRequests).toBe(2);
    expect(state.startBodies).toEqual([
      { accountKey: ACCOUNT_KEY },
      { accountKey: ACCOUNT_KEY },
    ]);
    expect(screen.getByTestId("copilot-device-user-code")).toHaveTextContent(USER_CODE);
    expect(screen.queryByTestId("copilot-device-error")).not.toBeInTheDocument();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1", "flow-2"]);
  });

  it("falls back to the safe locale message when a terminal answer carries none", async () => {
    const { state, handlers } = createCopilotStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      { status: "expired", errorMessage: null },
    );
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.getByTestId("copilot-device-error")).toHaveTextContent(
      "The one-time code expired. Start over.",
    );
  });

  it("surfaces the safe start refusal without leaving device state behind", async () => {
    const { state, handlers } = createCopilotStore();
    // MSW v2 keeps the first matching handler, so the refusal must be registered first.
    server.use(
      http.post(COPILOT_START_PATH, () =>
        HttpResponse.json(
          { error: { code: "copilot_flow_limit_reached", message: "Too many pending sign-ins. Try again later." } },
          { status: 409 },
        ),
      ),
      ...handlers,
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);

    expect(screen.getByTestId("copilot-device-error")).toHaveTextContent(
      "Too many pending sign-ins. Try again later.",
    );
    expect(state.pollRequests).toEqual([]);

    await flushTimers(60_000);
    expect(state.pollRequests).toEqual([]);
  });

  it("cancels the flow on close and schedules no further polls", async () => {
    const { state, handlers } = createCopilotStore();
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await flushTimers(60_000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    // Reopening starts from the intro, not from the cancelled flow.
    const reopened = await openCopilotBranch(user);
    expect(within(reopened).getByTestId("copilot-device-start")).toBeInTheDocument();
    expect(within(reopened).queryByTestId("copilot-device-user-code")).not.toBeInTheDocument();
  });

  it("ignores a late success after the owning section unmounts", async () => {
    let finishPoll: ((response: Response) => void) | undefined;
    const { handlers } = createCopilotStore();
    server.use(
      ...handlers,
      http.post(COPILOT_POLL_PATH, () => {
        return new Promise<Response>((resolve) => {
          finishPoll = resolve;
        });
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    const view = renderSection();
    await startCopilotFlow(user);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    view.unmount();
    await act(async () => {
      finishPoll?.(
        HttpResponse.json({
          status: "success",
          account: createProviderAccount({ provider: "github_copilot", accountKey: ACCOUNT_KEY }),
          created: true,
          sessionExpiresAt: "2026-12-20T15:00:00Z",
          sessionRefreshInSeconds: 600,
        }),
      );
      await Promise.resolve();
    });

    expect(toastSuccess).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
  });

  it("switches between Copilot, Cursor, and the generic form without leftovers", async () => {
    const { state, handlers } = createCopilotStore();
    server.use(...handlers);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    renderSection();
    await startCopilotFlow(user);
    const dialog = screen.getByRole("dialog");

    // Leaving the Copilot branch cancels its flow.
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    expect(within(dialog).getByLabelText("Cursor user API key")).toBeInTheDocument();
    expect(within(dialog).queryByTestId("copilot-device-start")).not.toBeInTheDocument();
    const pollsWhenLeft = state.pollRequests.length;
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests.length).toBe(pollsWhenLeft);

    // The generic token form stays intact.
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "Grok" }));
    expect(within(dialog).getByLabelText("Access token")).toHaveAttribute("type", "password");
    expect(within(dialog).getByLabelText("Refresh token")).toHaveAttribute("type", "password");
    expect(within(dialog).queryByTestId("copilot-device-start")).not.toBeInTheDocument();

    // Returning to Copilot starts from the intro, not the cancelled flow.
    await user.click(within(dialog).getByRole("combobox", { name: "Provider" }));
    await user.click(await screen.findByRole("option", { name: "GitHub Copilot" }));
    expect(within(dialog).getByTestId("copilot-device-start")).toBeInTheDocument();
    expect(within(dialog).queryByTestId("copilot-device-user-code")).not.toBeInTheDocument();
    expect(state.startRequests).toBe(1);
  });
});
