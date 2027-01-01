import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";

import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import { GrokSourceSetupSchema } from "@/features/provider-accounts/schemas";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

// user-event clicks deadlock under vitest fake timers in this setup, so the
// interaction goes through RTL fireEvent (synchronous) while the fake clock
// drives the poll cadence.
const toastSuccess = vi.fn();
const toastError = vi.fn();
const toastWarning = vi.fn();

vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
    warning: (...args: unknown[]) => toastWarning(...args),
  },
}));

const VERIFICATION_URL = "https://accounts.x.ai/activate";
const USER_CODE = "WDJB-MJHT";
const BASE_INTERVAL_SECONDS = 5;
const LIFETIME_SECONDS = 600;

type PollAnswer = Record<string, unknown>;

function createGrokStore(initialAccounts: ReturnType<typeof createProviderAccount>[] = []) {
  const state = {
    accounts: [...initialAccounts],
    listRequests: 0,
    startRequests: 0,
    pollRequests: [] as string[],
    pollQueue: [] as PollAnswer[],
  };

  const handlers = [
    http.get("/api/provider-accounts", () => {
      state.listRequests += 1;
      return HttpResponse.json({ accounts: state.accounts });
    }),
    http.post("/api/provider-accounts/grok/auth/start", () => {
      state.startRequests += 1;
      return HttpResponse.json({
        flowId: `flow-${state.startRequests}`,
        verificationUrl: VERIFICATION_URL,
        userCode: USER_CODE,
        intervalSeconds: BASE_INTERVAL_SECONDS,
        expiresInSeconds: LIFETIME_SECONDS,
      });
    }),
    http.post("/api/provider-accounts/grok/auth/poll", async ({ request }) => {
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
            provider: "grok",
            accountKey: "grok-device-acct",
            email: "grok@example.com",
            displayName: "Grok device",
            sourceSetup: GrokSourceSetupSchema.nullish().parse(next.sourceSetup),
          }),
        ];
      }
      return HttpResponse.json(next);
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

async function flushTimers(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function openDeviceDialog() {
  fireEvent.click(screen.getByTestId("provider-accounts-grok-device"));
}

async function startFlow() {
  openDeviceDialog();
  await flushTimers();
  fireEvent.click(screen.getByRole("button", { name: "Start" }));
  await flushTimers();
}

describe("Grok device sign-in (provider accounts)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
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
  });

  it("keeps the manual token onboarding next to the device option", () => {
    const { state, handlers } = createGrokStore();
    server.use(...handlers);

    renderSection();

    expect(screen.getByTestId("provider-accounts-add")).toBeInTheDocument();
    expect(screen.getByTestId("provider-accounts-grok-device")).toBeInTheDocument();
    expect(state.startRequests).toBe(0);
  });

  it("keeps the dialog open when starting unmounts the focused Start button", async () => {
    vi.useRealTimers();
    const { state, handlers } = createGrokStore();
    server.use(...handlers);
    const user = userEvent.setup();

    renderSection();
    await user.click(screen.getByTestId("provider-accounts-grok-device"));
    await user.click(screen.getByTestId("grok-device-start"));

    expect(await screen.findByTestId("grok-device-user-code")).toHaveTextContent(USER_CODE);
    expect(screen.getByTestId("grok-device-dialog")).toBeInTheDocument();
    expect(state.startRequests).toBe(1);
  });

  it("shows the verification page, user code and lifetime, then polls on the announced interval", async () => {
    const { state, handlers } = createGrokStore();
    state.pollQueue.push({
      status: "pending",
      intervalSeconds: BASE_INTERVAL_SECONDS,
      expiresInSeconds: LIFETIME_SECONDS - 5,
    });
    server.use(...handlers);

    renderSection();
    await startFlow();

    expect(screen.getByTestId("grok-device-user-code")).toHaveTextContent(USER_CODE);
    expect(screen.getByTestId("grok-device-verification-url")).toHaveTextContent(VERIFICATION_URL);
    expect(screen.getByTestId("grok-device-dialog").textContent).toContain("10:00");
    expect(state.pollRequests).toEqual([]);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    // The pending answer re-arms the timer from the reported interval hint.
    await flushTimers(BASE_INTERVAL_SECONDS * 1000 - 1);
    expect(state.pollRequests).toEqual(["flow-1"]);
    await flushTimers(1);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);
    expect(screen.queryByTestId("grok-device-error")).not.toBeInTheDocument();
  });

  it("slows the poll cadence down when the provider answers slow_down", async () => {
    const { state, handlers } = createGrokStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS + 5, errorMessage: null },
    );
    server.use(...handlers);

    renderSection();
    await startFlow();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    // Widened interval (+5s) is honored: no third poll inside the old window.
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1", "flow-1"]);
    expect(screen.getByTestId("grok-device-user-code")).toBeInTheDocument();
  });

  it("closes the dialog, toasts and refreshes the list on success", async () => {
    const { state, handlers } = createGrokStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      {
        status: "success",
        account: createProviderAccount({
          provider: "grok",
          accountKey: "grok-device-acct",
          email: "grok@example.com",
        }),
        created: true,
        previousState: null,
      },
    );
    server.use(...handlers);
    renderSection();
    await startFlow();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);
    const listRequestsBefore = state.listRequests;
    expect(listRequestsBefore).toBe(1);

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(toastSuccess).toHaveBeenCalledWith("Provider account added");
    expect(state.listRequests).toBe(listRequestsBefore + 1);
    // Query publishes the refetched list on the next timer tick after the successful poll.
    await flushTimers(1);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);
    expect(screen.getByTestId("provider-account-row")).toBeInTheDocument();
    expect(screen.getByText("grok-device-acct")).toBeInTheDocument();
    expect(screen.queryByTestId("grok-device-error")).not.toBeInTheDocument();
    expect(screen.queryByTestId("grok-source-setup")).not.toBeInTheDocument();
    expect(toastWarning).not.toHaveBeenCalled();
  });

  it("continues from the saved account to Grok access without another sign-in", async () => {
    const { state, handlers } = createGrokStore();
    const setup = { status: "configured", sourceId: "src_grok_subscription", models: ["grok/observed"], lastSuccessAt: null } as const;
    state.pollQueue.push({
      status: "success", created: true,
      account: createProviderAccount({ accountKey: "grok-device-acct" }),
      sourceSetup: setup,
    });
    server.use(...handlers, http.get("/api/api-keys/", () => HttpResponse.json([])));
    renderSection();
    await startFlow();
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(1);
    await flushTimers(1);
    const access = screen.getByRole("dialog", { name: "Grok client access" });
    expect(within(access).getByText("grok/observed")).toBeInTheDocument();
    expect(within(access).getByRole("link", { name: "Manage API keys" })).toHaveAttribute("href", "/apis");
    expect(access).not.toHaveTextContent(USER_CODE);
    expect(access).not.toHaveTextContent("flow-1");
    expect(state.pollRequests).toEqual(["flow-1"]);
    expect(state.startRequests).toBe(1);
  });

  it("retries catalog discovery in the handoff before loading keys without repeating the device flow", async () => {
    const { state, handlers } = createGrokStore();
    const keys = vi.fn();
    state.pollQueue.push({
      status: "success", created: true,
      account: createProviderAccount({ accountKey: "grok-device-acct" }),
      sourceSetup: { status: "catalog_unavailable", sourceId: null, models: [], lastSuccessAt: null },
    });
    const apply = vi.fn();
    server.use(...handlers,
      http.post("/api/provider-accounts/grok/auth/sync/preview", () => HttpResponse.json({
        status: "ready", action: "create", sourceId: "src_grok_subscription", revision: "a".repeat(64),
        currentSourceId: null, candidates: [], addedModels: ["grok/observed"], retainedModels: [],
        disabledModels: [], unconfirmedModels: [], conflicts: [],
      })),
      http.post("/api/provider-accounts/grok/auth/sync/apply", async ({ request }) => {
        apply(await request.json());
        const sourceSetup = GrokSourceSetupSchema.parse({
          status: "configured", sourceId: "src_grok_subscription", models: ["grok/observed"], lastSuccessAt: null,
        });
        state.accounts = state.accounts.map((account) => ({ ...account, sourceSetup }));
        return HttpResponse.json(sourceSetup);
      }),
      http.get("/api/api-keys/", () => { keys(); return HttpResponse.json([]); }),
    );
    renderSection();
    await startFlow();
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(1);
    const access = within(screen.getByRole("dialog", { name: "Grok client access" }));
    expect(access.getByText("Grok model catalog unavailable")).toBeInTheDocument();
    expect(keys).not.toHaveBeenCalled();
    fireEvent.click(access.getByRole("button", { name: "Retry Grok model sync" }));
    await flushTimers(2);
    const review = within(screen.getByRole("dialog", { name: "Review Grok models" }));
    expect(review.getByText("grok/observed")).toBeInTheDocument();
    expect(apply).not.toHaveBeenCalled();
    expect(keys).not.toHaveBeenCalled();
    fireEvent.click(review.getByRole("button", { name: "Apply changes" }));
    await flushTimers(2);
    await flushTimers(2);
    expect(apply.mock.calls).toEqual([[{ accountKey: "grok-device-acct", sourceId: "src_grok_subscription", revision: "a".repeat(64) }]]);
    expect(access.getByText("grok/observed")).toBeInTheDocument();
    expect(keys).toHaveBeenCalledTimes(1);
    expect(state.startRequests).toBe(1);
    expect(state.pollRequests).toHaveLength(1);
    expect(toastWarning).not.toHaveBeenCalled();
  });

  it("keeps sign-in successful when the top-level source setup fails", async () => {
    const { state, handlers } = createGrokStore();
    state.pollQueue.push({
      status: "success",
      created: true,
      sourceSetup: {
        status: "catalog_unavailable",
        sourceId: null,
        models: [],
        lastSuccessAt: null,
      },
    });
    server.use(...handlers);

    renderSection();
    await startFlow();
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(toastSuccess).toHaveBeenCalledWith("Provider account added");
    expect(toastWarning).toHaveBeenCalledWith("Grok model catalog unavailable");
    expect(toastError).not.toHaveBeenCalled();
    expect(state.startRequests).toBe(1);
  });

  it("stops on terminal denial with a safe message and restarts a fresh flow", async () => {
    const { state, handlers } = createGrokStore();
    state.pollQueue.push(
      { status: "pending", intervalSeconds: BASE_INTERVAL_SECONDS },
      { status: "denied", errorMessage: "Device authorization was denied by the provider." },
    );
    server.use(...handlers);

    renderSection();
    await startFlow();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.getByTestId("grok-device-error")).toHaveTextContent(
      "Device authorization was denied by the provider.",
    );
    expect(screen.getByTestId("grok-device-dialog").textContent).not.toContain("10:00");
    expect(toastError).not.toHaveBeenCalled();

    // A terminal flow schedules nothing further.
    await flushTimers(60_000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1"]);

    fireEvent.click(screen.getByTestId("grok-device-retry"));
    await flushTimers();

    expect(state.startRequests).toBe(2);
    expect(screen.getByTestId("grok-device-user-code")).toHaveTextContent(USER_CODE);
    expect(screen.queryByTestId("grok-device-error")).not.toBeInTheDocument();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1", "flow-1", "flow-2"]);
  });

  it("cancels the flow on close and schedules no further polls", async () => {
    const { state, handlers } = createGrokStore();
    server.use(...handlers);

    renderSection();
    await startFlow();

    await flushTimers(BASE_INTERVAL_SECONDS * 1000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    const dialog = screen.getByTestId("grok-device-dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await flushTimers();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await flushTimers(60_000);
    expect(state.pollRequests).toEqual(["flow-1"]);

    // Reopening starts from a clean intro, not from the cancelled flow.
    openDeviceDialog();
    await flushTimers();
    expect(screen.getByRole("button", { name: "Start" })).toBeInTheDocument();
    expect(screen.queryByTestId("grok-device-user-code")).not.toBeInTheDocument();
  });

  it("ignores a late success after the owning section unmounts", async () => {
    let finishPoll: ((response: Response) => void) | undefined;
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/provider-accounts/grok/auth/start", () =>
        HttpResponse.json({
          flowId: "flow-late",
          verificationUrl: VERIFICATION_URL,
          userCode: USER_CODE,
          intervalSeconds: BASE_INTERVAL_SECONDS,
          expiresInSeconds: LIFETIME_SECONDS,
        }),
      ),
      http.post("/api/provider-accounts/grok/auth/poll", () => {
        return new Promise<Response>((resolve) => {
          finishPoll = resolve;
        });
      }),
    );
    const view = renderSection();
    await startFlow();
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    view.unmount();
    await act(async () => {
      finishPoll?.(HttpResponse.json({ status: "success" }));
      await Promise.resolve();
    });

    expect(toastSuccess).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
  });

  it("renders the operator-facing code only and never logs or leaks the flow id", async () => {
    const consoleSpies = ["log", "info", "warn", "error", "debug"].map((method) =>
      vi.spyOn(console, method as "log").mockImplementation(() => {}),
    );
    const { state, handlers } = createGrokStore();
    server.use(...handlers);

    renderSection();
    await startFlow();
    await flushTimers(BASE_INTERVAL_SECONDS * 1000);

    expect(screen.getByTestId("grok-device-user-code")).toHaveTextContent(USER_CODE);
    const dialogText = screen.getByTestId("grok-device-dialog").textContent ?? "";
    expect(dialogText).toContain(USER_CODE);
    expect(dialogText).not.toContain("flow-1");
    expect(document.body.textContent).not.toContain("flow-1");
    expect(state.pollRequests).toEqual(["flow-1"]);

    for (const spy of consoleSpies) {
      for (const call of spy.mock.calls) {
        expect(JSON.stringify(call)).not.toContain("flow-1");
        expect(JSON.stringify(call)).not.toContain(USER_CODE);
      }
    }
  });

  it("disables the device option without write access", () => {
    useAuthStore.setState({ permissions: ["read", "conversations:read:all", "dashboard:read:all"] });
    const { state, handlers } = createGrokStore();
    server.use(...handlers);

    renderSection();

    expect(screen.getByTestId("provider-accounts-grok-device")).toBeDisabled();
    expect(state.startRequests).toBe(0);
  });
});
