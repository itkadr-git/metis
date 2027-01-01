import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ProviderAccountsSection } from "@/features/provider-accounts/components/provider-accounts-section";
import type { GrokSourceSetup } from "@/features/provider-accounts/schemas";
import { ADMIN_PERMISSIONS, createApiKey, createModelSource, createProviderAccount } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";

const notSynced: GrokSourceSetup = { status: "not_synced", sourceId: null, models: [], lastSuccessAt: null };
const configured: GrokSourceSetup = {
  status: "configured",
  sourceId: "grok-source",
  models: ["grok/grok-code-fast-1", "grok/grok-4"],
  lastSuccessAt: "2026-03-01T10:00:00Z",
};

const syncPath = "/api/provider-accounts/grok/auth/sync";
const revision = "a".repeat(64);
const candidate = { id: "grok-source", name: "Custom", isEnabled: true, compatible: true };
const createPlan = {
  status: "ready", action: "create", revision, sourceId: "grok-source", currentSourceId: null,
  candidates: [], addedModels: configured.models, retainedModels: [], disabledModels: [], unconfirmedModels: [], conflicts: [],
};
const manualPlan = {
  ...createPlan, action: "adopt", currentSourceId: "old", addedModels: ["grok/new"],
  retainedModels: ["grok/local"], disabledModels: ["grok/off"], unconfirmedModels: ["grok/other"],
  candidates: [candidate, { ...candidate, id: "old" }, { ...candidate, id: "off", isEnabled: false },
    { ...candidate, id: "invalid", compatible: false }],
};

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 30_000 }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <ProviderAccountsSection />
    </QueryClientProvider>,
  );
  return queryClient;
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

describe("Grok model source setup", () => {
  it.each([
    ["renewing", "Renewing Grok access"],
    ["retry", "Waiting to retry Grok renewal"],
    ["unconfirmed", "Grok renewal could not be confirmed"],
    ["exhausted", "Grok renewal retry failed"],
    ["rejected", "xAI rejected access"],
  ] as const)("explains %s without offering an unusable sync action", async (accessRecovery, message) => {
    const pending = accessRecovery === "renewing" || accessRecovery === "retry";
    const retryNotBefore = accessRecovery === "retry" ? "2027-01-02T10:03:00Z" : undefined;
    const reads = vi.fn();
    server.use(http.get("/api/provider-accounts", () => {
      reads();
      return HttpResponse.json({ accounts: [{ ...createProviderAccount(), sourceSetup: {
        ...notSynced, status: pending ? "syncing" : "reauth_required", accessRecovery, retryNotBefore,
      } }] });
    }));
    renderSection();
    const row = within(await screen.findByTestId("provider-account-row"));
    expect(row.getByTestId("grok-source-setup")).toHaveTextContent(message);
    expect(row.queryByRole("button", { name: /Grok model/i })).toBeNull();
    if (pending) {
      expect(row.queryByText(/requires re-authentication/)).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Refresh Grok status" }));
      await waitFor(() => expect(reads).toHaveBeenCalledTimes(2));
    }
    if (retryNotBefore) expect(row.getByTestId("grok-retry-time")).toHaveAttribute("datetime", retryNotBefore);
    else expect(row.queryByTestId("grok-retry-time")).toBeNull();
  });

  it("shows the configured source, public model names and explicit key assignment", async () => {
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({
      accounts: [{ ...createProviderAccount(), sourceSetup: configured }],
    })));

    renderSection();
    const row = within(await screen.findByTestId("provider-account-row"));
    expect(row.getByText("Active")).toBeInTheDocument();
    expect(row.getByText("Grok model source configured")).toBeInTheDocument();
    expect(row.getByText("grok/grok-code-fast-1")).toBeInTheDocument();
    expect(row.getByText("grok/grok-4")).toBeInTheDocument();
    expect(row.getByText("Grant your API key access to the Grok source before using these models.")).toBeInTheDocument();
  });

  it("shows the synchronized plan, quota windows and partial refresh status", async () => {
    server.use(http.get("/api/provider-accounts", () => HttpResponse.json({
      accounts: [{
        ...createProviderAccount(),
        sourceSetup: {
          ...configured,
          billing: {
            plan: "SuperGrok Heavy",
            usagePercent: 12.5,
            usedPercent: 20,
            monthlyLimitCents: 150000,
            usedCents: 30000,
            periodStart: "2026-01-01",
            periodEnd: "2026-01-07",
            billingPeriodStart: "2026-01-01",
            billingPeriodEnd: "2026-01-31",
            prepaidBalance: null,
            onDemandCap: null,
            onDemandUsed: null,
            partial: true,
            failedWindows: ["weekly"],
            observedAt: "2026-03-01T10:00:00Z",
          },
        },
      }],
    })));

    renderSection();
    const billing = within(await screen.findByTestId("grok-billing-observation"));
    expect(billing.getByText("Plan: SuperGrok Heavy")).toBeInTheDocument();
    const weekly = within(billing.getByTestId("grok-quota-weekly"));
    expect(weekly.getByText("Used: 12.5%")).toBeVisible();
    expect(weekly.getByText("Remaining: 87.5%")).toBeVisible();
    expect(weekly.getByText("Last saved value")).toBeVisible();
    expect(weekly.getByText("2026-01-07")).toBeVisible();
    expect(weekly.getByText("Observation time unknown")).toBeVisible();
    const monthly = within(billing.getByTestId("grok-quota-monthly"));
    expect(monthly.getByText("Used: 20%")).toBeVisible();
    expect(monthly.getByText("Remaining: 80%")).toBeVisible();
    expect(monthly.queryByText("Last saved value")).toBeNull();
    expect(monthly.getByText("2026-01-31")).toBeVisible();
  });

  it("reviews a saved account, preserves the key policy, and rereads assignments on reopen", async () => {
    const user = userEvent.setup();
    const account = createProviderAccount({ sourceSetup: configured });
    let key = createApiKey({
      name: "Landman test", sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm"],
      allowedModels: ["grok/grok-4", "local-model"], enforcedModel: "grok/grok-4",
    });
    const writes: unknown[] = [];
    const reads = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account] })),
      http.get("/api/api-keys/", () => { reads(); return HttpResponse.json([key]); }),
      http.get("/api/model-sources/", () => HttpResponse.json({ sources: [
        createModelSource(), createModelSource({ id: "grok-source", name: "Grok" }),
      ] })),
      http.patch("/api/api-keys/:id", async ({ request }) => {
        writes.push(await request.json());
        key = { ...key, assignedSourceIds: ["src_vllm", "grok-source"] };
        return HttpResponse.json(key);
      }),
    );
    renderSection();
    const open = await screen.findByRole("button", { name: "Set up API key access" });
    expect(reads).not.toHaveBeenCalled();
    await user.click(open);
    const dialog = within(await screen.findByRole("dialog", { name: "Grok client access" }));
    const picker = await dialog.findByRole("combobox", { name: "API keys" });
    await user.selectOptions(picker, key.id);
    const models = dialog.getByRole("list", { name: "Models allowed by this key" });
    expect(models).toHaveTextContent("grok/grok-4");
    expect(models).not.toHaveTextContent("grok/grok-code-fast-1");
    await user.click(dialog.getByRole("button", { name: "Review assignment" }));
    const editor = within(await screen.findByRole("dialog", { name: "Edit API key" }));
    expect(await editor.findByText("Added assignments: Grok (grok-source)")).toBeInTheDocument();
    expect(writes).toEqual([]);
    await user.click(editor.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toEqual([{
      assignedSourceIds: ["src_vllm", "grok-source"],
      expectedSourcePolicy: {
        sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm"],
        allowedModels: ["grok/grok-4", "local-model"], enforcedModel: "grok/grok-4", isActive: true,
      },
    }]));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(open);
    await user.selectOptions(await screen.findByRole("combobox", { name: "API keys" }), key.id);
    expect(await screen.findByText("This key already has access to the Grok source.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review assignment" })).not.toBeInTheDocument();
    expect(reads.mock.calls.length).toBeGreaterThan(1);
    expect(writes).toHaveLength(1);
  });

  it("shows the reason each ineligible key cannot be assigned and allows cancellation", async () => {
    const user = userEvent.setup();
    const keys = [
      createApiKey({ id: "off", name: "Inactive", isActive: false }),
      createApiKey({ id: "expired", name: "Old", expiresAt: "2000-01-01T00:00:00Z", allowedModels: null }),
      createApiKey({ id: "restricted", name: "Other model", allowedModels: ["gpt-5.4"] }),
      createApiKey({ id: "forced", name: "Forced", allowedModels: null, enforcedModel: "gpt-5.4" }),
      createApiKey({ id: "ok", name: "Eligible", allowedModels: null }),
    ];
    const write = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount({ sourceSetup: configured })] })),
      http.get("/api/api-keys/", () => HttpResponse.json(keys)),
      http.patch("/api/api-keys/:id", write),
    );
    renderSection();
    await user.click(await screen.findByRole("button", { name: "Set up API key access" }));
    const picker = await screen.findByRole("combobox", { name: "API keys" });
    for (const [id, message] of [
      ["off", "This key is disabled."], ["expired", "This key has expired."],
      ["restricted", "The model policy on this key excludes the available Grok models."],
      ["forced", "The model policy on this key excludes the available Grok models."],
    ] as const) {
      await user.selectOptions(picker, id);
      expect(screen.getByText(message)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Review assignment" })).not.toBeInTheDocument();
    }
    await user.selectOptions(picker, "ok");
    await user.click(screen.getByRole("button", { name: "Review assignment" }));
    expect(await screen.findByText("Only the selected sources will be available.")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(write).not.toHaveBeenCalled();
  });

  it("hides cached keys on a failed reread and retries without showing private details", async () => {
    const user = userEvent.setup();
    const key = createApiKey({ name: "Known key", allowedModels: null });
    let failing = false;
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount({ sourceSetup: configured })] })),
      http.get("/api/api-keys/", () => failing
        ? HttpResponse.json({ error: { code: "unavailable", message: "Internal test detail" } }, { status: 503 })
        : HttpResponse.json([key])),
    );
    renderSection();
    const open = await screen.findByRole("button", { name: "Set up API key access" });
    await user.click(open);
    await screen.findByRole("option", { name: "Known key" });
    await user.keyboard("{Escape}");
    failing = true;
    await user.click(open);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load API keys.");
    expect(screen.queryByText("Internal test detail")).not.toBeInTheDocument();
    expect(screen.queryByText("Known key")).not.toBeInTheDocument();
    failing = false;
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("option", { name: "Known key" })).toBeInTheDocument();
    expect(screen.queryByText(key.keyPrefix)).not.toBeInTheDocument();
  });

  it.each(["paused", "replaced", "missing", "unavailable"])("rejects the draft if the account is %s at confirmation", async (scenario) => {
    const user = userEvent.setup();
    const account = createProviderAccount({ sourceSetup: configured });
    const key = createApiKey({ allowedModels: null });
    const write = vi.fn();
    let changed = false;
    server.use(
      http.get("/api/provider-accounts", () => {
        if (!changed) return HttpResponse.json({ accounts: [account] });
        if (scenario === "unavailable") return new HttpResponse(null, { status: 503 });
        return HttpResponse.json({ accounts: scenario === "missing" ? [] : [{
          ...account,
          state: scenario === "paused" ? "paused" : "active",
          sourceSetup: scenario === "replaced" ? { ...configured, models: ["grok/new"] } : configured,
        }] });
      }),
      http.get("/api/api-keys/", () => HttpResponse.json([key])),
      http.patch("/api/api-keys/:id", write),
    );
    renderSection();
    await user.click(await screen.findByRole("button", { name: "Set up API key access" }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "API keys" }), key.id);
    await user.click(screen.getByRole("button", { name: "Review assignment" }));
    changed = true;
    await user.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByText("The account or model catalog changed. Review access again.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Edit API key" })).not.toBeInTheDocument();
    expect(write).not.toHaveBeenCalled();
  });

  it.each(["read-only", "no-key-permission", "own-scope", "paused", "missing-source", "empty-models"])("blocks access setup for %s", async (scenario) => {
    if (scenario === "own-scope") useAuthStore.setState({ permissions: ADMIN_PERMISSIONS.map((perm) => perm.replace("api_keys:read:all", "api_keys:read:own")) });
    if (scenario === "read-only") useAuthStore.setState({ canWrite: false, permissions: ["read", "conversations:read:all"] });
    if (scenario === "no-key-permission") useAuthStore.setState({ permissions: ["read", "write", "accounts:write:all", "conversations:read:all"] });
    const read = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount({
        state: scenario === "paused" ? "paused" : "active",
        sourceSetup: { ...configured, sourceId: scenario === "missing-source" ? null : configured.sourceId,
          models: scenario === "empty-models" ? [] : configured.models },
      })] })),
      http.get("/api/api-keys/", read),
    );
    renderSection();
    await screen.findByTestId("provider-account-row");
    expect(screen.queryByRole("button", { name: "Set up API key access" })).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
  });

  it("previews a source choice before any write, preserves settings on cancel and discards the selection", async () => {
    const user = userEvent.setup();
    const writes = vi.fn();
    const previews = vi.fn();
    const account = createProviderAccount({ sourceSetup: notSynced });
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account] })),
      http.post(syncPath, () => { writes("direct"); return HttpResponse.json(configured); }),
      http.post(`${syncPath}/apply`, () => { writes("apply"); return HttpResponse.json(configured); }),
      http.post(`${syncPath}/preview`, async ({ request }) => {
        const body = await request.json() as { sourceId?: string };
        previews(body);
        return HttpResponse.json(body.sourceId ? manualPlan : {
          ...createPlan, status: "choose_source", sourceId: null, revision: null, action: null,
          candidates: manualPlan.candidates, addedModels: [],
        });
      }),
    );
    renderSection();
    const open = await screen.findByRole("button", { name: "Sync Grok models" });
    await user.click(open);
    expect(writes).not.toHaveBeenCalled();
    const dialog = within(await screen.findByRole("dialog", { name: "Review Grok models" }));
    const select = await dialog.findByRole("combobox", { name: "Grok source" });
    expect(select).toHaveValue("");
    expect(dialog.queryByRole("button", { name: "Apply changes" })).not.toBeInTheDocument();
    for (const id of ["off", "invalid"]) expect(select.querySelector(`option[value="${id}"]`)).toBeDisabled();
    await user.selectOptions(select, candidate.id);
    await dialog.findByRole("button", { name: "Apply changes" });
    expect(dialog.getByText(/Keys assigned only to the previous source/)).toBeInTheDocument();
    expect(dialog.getByText(/entire Grok pool/)).toBeInTheDocument();
    for (const [label, model] of [["Models to add", "grok/new"], ["Models to keep", "grok/local"],
      ["Models kept disabled", "grok/off"], ["Not confirmed for this account", "grok/other"]] as const) {
      expect(dialog.getByRole("list", { name: label })).toHaveTextContent(model);
    }
    expect(screen.queryByText(revision)).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(open);
    expect(await screen.findByRole("combobox", { name: "Grok source" })).toHaveValue("");
    expect(previews.mock.calls).toEqual([[{ accountKey: account.accountKey }],
      [{ accountKey: account.accountKey, sourceId: candidate.id }], [{ accountKey: account.accountKey }]]);
    await user.keyboard("{Escape}");
    expect(writes).not.toHaveBeenCalled();
  });

  it("retries a saved account after a failed catalog check without restarting sign-in", async () => {
    const user = userEvent.setup();
    const account = createProviderAccount();
    let sourceSetup = notSynced;
    const preview = vi.fn();
    const apply = vi.fn();
    const start = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [{ ...account, sourceSetup }] })),
      http.post("/api/provider-accounts/grok/auth/start", start),
      http.post(`${syncPath}/preview`, async ({ request }) => {
        preview(await request.json());
        return HttpResponse.json(preview.mock.calls.length === 1
          ? { ...createPlan, status: "catalog_unavailable", action: null, revision: null, sourceId: null, addedModels: [] }
          : createPlan);
      }),
      http.post(`${syncPath}/apply`, async ({ request }) => {
        apply(await request.json());
        sourceSetup = configured;
        return HttpResponse.json(sourceSetup);
      }),
    );

    const queryClient = renderSection();
    const dependentKeys = [["model-sources", "list"], ["api-keys", "list"], ["models"]];
    for (const key of dependentKeys) queryClient.setQueryData(key, []);
    const row = within(await screen.findByTestId("provider-account-row"));
    expect(row.getByText("Grok models not yet synchronized")).toBeInTheDocument();
    await user.click(row.getByRole("button", { name: "Sync Grok models" }));

    const dialog = within(await screen.findByRole("dialog", { name: "Review Grok models" }));
    expect(await dialog.findByText("Grok model catalog unavailable")).toBeInTheDocument();
    expect(row.getByText("Active")).toBeInTheDocument();
    expect(row.queryByText("grok/grok-code-fast-1")).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Refresh comparison" }));
    const confirm = await dialog.findByRole("button", { name: "Apply changes" });
    expect(apply).not.toHaveBeenCalled();
    expect(dialog.getByText("Create a Grok source")).toBeInTheDocument();
    await user.click(confirm);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await row.findByText("Grok model source configured")).toBeInTheDocument();
    expect(preview.mock.calls).toEqual([[{ accountKey: account.accountKey }], [{ accountKey: account.accountKey }]]);
    expect(apply.mock.calls).toEqual([[{ accountKey: account.accountKey, sourceId: candidate.id, revision }]]);
    expect(start).not.toHaveBeenCalled();
    for (const key of dependentKeys) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
  });

  it("offers an explicit retry after a failed request and keeps the last known setup", async () => {
    const user = userEvent.setup();
    let completeRequest: (response: Response) => void = () => {};
    const sync = vi.fn(() => new Promise<Response>((resolve) => { completeRequest = resolve; }));
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({
        accounts: [{ ...createProviderAccount(), sourceSetup: configured }],
      })),
      http.post(`${syncPath}/preview`, sync),
    );

    renderSection();
    const row = within(await screen.findByTestId("provider-account-row"));
    const button = row.getByRole("button", { name: "Sync Grok models" });
    await user.click(button);
    const dialog = within(await screen.findByRole("dialog", { name: "Review Grok models" }));
    expect(await dialog.findByText("Checking available models…")).toBeInTheDocument();
    expect(button).toBeDisabled();
    await waitFor(() => expect(sync).toHaveBeenCalledTimes(1));
    completeRequest(HttpResponse.json({ error: { message: "Internal test detail" } }, { status: 500 }));

    expect(await dialog.findByRole("alert")).toHaveTextContent("Could not load the comparison. Try again.");
    expect(screen.queryByText("Internal test detail")).not.toBeInTheDocument();
    expect(row.getByText("Grok model source configured")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Refresh comparison" })).toBeEnabled();
    expect(sync).toHaveBeenCalledTimes(1);
  });

  it.each([409, 503])("discards a failed confirmation (%s) and requires review of the new revision", async (status) => {
    const user = userEvent.setup();
    const account = createProviderAccount({ sourceSetup: notSynced });
    const writes: unknown[] = [];
    const previews = vi.fn();
    const next = "b".repeat(64);
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account] })),
      http.post(`${syncPath}/preview`, () => {
        previews();
        return HttpResponse.json(writes.length ? { ...createPlan, revision: next, addedModels: ["grok/new"] } : createPlan);
      }),
      http.post(`${syncPath}/apply`, async ({ request }) => {
        writes.push(await request.json());
        if (writes.length === 1) return HttpResponse.json({ error: {
          code: status === 409 ? "grok_preview_changed" : "grok_apply_failed", message: "Internal test detail",
        } }, { status });
        account.sourceSetup = { ...configured, models: ["grok/new"] };
        return HttpResponse.json(account.sourceSetup);
      }),
    );
    renderSection();
    await user.click(await screen.findByRole("button", { name: "Sync Grok models" }));
    const review = within(await screen.findByRole("dialog", { name: "Review Grok models" }));
    await user.click(await review.findByRole("button", { name: "Apply changes" }));
    expect(await review.findByRole("alert")).toHaveTextContent(status === 409 ? "The plan changed" : "Could not verify the result");
    expect(review.queryByText("Internal test detail")).not.toBeInTheDocument();
    expect(review.queryByRole("button", { name: "Apply changes" })).not.toBeInTheDocument();
    expect(review.queryByText(configured.models[0])).not.toBeInTheDocument();
    expect(previews).toHaveBeenCalledTimes(1);
    await user.click(review.getByRole("button", { name: "Refresh comparison" }));
    await review.findByText("grok/new");
    expect(writes).toHaveLength(1);
    await user.click(review.getByRole("button", { name: "Apply changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(writes).toEqual([revision, next].map((value) => ({ accountKey: account.accountKey, sourceId: candidate.id, revision: value })));
    expect(previews).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["colliding names", { ...manualPlan, status: "model_conflict", conflicts: ["grok/local"], revision: null, action: null }],
    ["missing revision", { ...createPlan, revision: null }],
    ["disabled candidate", { ...manualPlan, sourceId: "off" }],
    ["incompatible candidate", { ...manualPlan, sourceId: "invalid" }],
    ["unknown candidate", { ...manualPlan, sourceId: "missing" }],
  ] as const)("keeps %s non-actionable", async (_, plan) => {
    const user = userEvent.setup();
    const apply = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [createProviderAccount({ sourceSetup: notSynced })] })),
      http.post(`${syncPath}/preview`, () => HttpResponse.json(plan)),
      http.post(`${syncPath}/apply`, apply),
    );
    renderSection();
    await user.click(await screen.findByRole("button", { name: "Sync Grok models" }));
    const review = within(await screen.findByRole("dialog", { name: "Review Grok models" }));
    await review.findByRole("alert");
    if (plan.status === "model_conflict") expect(review.getByRole("list", { name: "Name conflicts" })).toHaveTextContent("grok/local");
    expect(review.queryByRole("button", { name: "Apply changes" })).not.toBeInTheDocument();
    expect(apply).not.toHaveBeenCalled();
  });

  it.each(["read-only", "inactive", "legacy", "no-write", "own-scope"])("offers no sync action for a %s row", async (scenario) => {
    if (scenario === "no-write") useAuthStore.setState({ canWrite: false });
    if (scenario === "own-scope") useAuthStore.setState({ permissions: ADMIN_PERMISSIONS.map((p) => p.replace("accounts:write:all", "accounts:write:own")) });
    if (scenario === "read-only") {
      useAuthStore.setState({ permissions: ["read", "conversations:read:all"] });
    }
    const sync = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [{
        ...createProviderAccount({ state: scenario === "inactive" ? "paused" : "active" }),
        sourceSetup: scenario === "legacy" ? undefined : notSynced,
      }] })),
      http.post("/api/provider-accounts/grok/auth/sync", sync),
    );

    renderSection();
    const row = within(await screen.findByTestId("provider-account-row"));
    expect(row.queryByRole("button", { name: /sync grok models/i })).not.toBeInTheDocument();
    if (scenario === "legacy") {
      expect(row.queryByTestId("grok-source-setup")).not.toBeInTheDocument();
    } else {
      expect(row.getByTestId("grok-source-setup")).toBeInTheDocument();
    }
    expect(sync).not.toHaveBeenCalled();
  });

  it("runs one confirmed probe and shows its sanitized result", async () => {
    const user = userEvent.setup();
    const account = createProviderAccount({ sourceSetup: configured });
    const key = createApiKey({
      name: "Assigned key",
      sourceAssignmentScopeEnabled: true,
      assignedSourceIds: ["grok-source"],
      allowedModels: null,
    });
    const probe = vi.fn();
    server.use(
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account] })),
      http.get("/api/api-keys/", () => HttpResponse.json([key])),
      http.post("/api/provider-accounts/grok/probe", async ({ request }) => {
        probe(await request.json());
        return HttpResponse.json({
          outcome: "success",
          probeId: "probe-1",
          startedAt: "2026-03-01T10:00:00Z",
          completedAt: "2026-03-01T10:00:01Z",
          publicModel: "grok/grok-4",
          actualModel: "grok-upstream",
          upstreamResponseId: "resp-1",
        });
      }),
    );

    renderSection();
    await user.click(await screen.findByRole("button", { name: "Set up API key access" }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "API keys" }), key.id);
    await user.click(await screen.findByRole("button", { name: "Check access" }));

    expect(await screen.findByText("Check succeeded")).toBeInTheDocument();
    expect(screen.getByText("grok-upstream")).toBeInTheDocument();
    expect(screen.getByText("Request ID: resp-1")).toBeInTheDocument();
    expect(probe).toHaveBeenCalledWith({
      accountKey: account.accountKey,
      apiKeyId: key.id,
      model: "grok/grok-code-fast-1",
      confirmed: true,
    });
  });
});
