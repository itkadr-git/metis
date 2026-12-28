import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { ApisPage } from "@/features/apis/components/apis-page";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createApiKey, createApiKeyCreateResponse, createModelSource } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

const initial = createApiKey({ sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm"] });
const expectedPolicy = {
  sourceAssignmentScopeEnabled: true,
  assignedSourceIds: ["src_vllm"],
  allowedModels: initial.allowedModels,
  enforcedModel: initial.enforcedModel,
  isActive: initial.isActive,
};

async function openEditor() {
  const user = userEvent.setup();
  renderWithProviders(<ApisPage />);
  await user.click(await screen.findByRole("button", { name: "Actions" }));
  await user.click(screen.getByRole("menuitem", { name: "Edit" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit API key" });
  return { user, dialog };
}

describe("API key source policy on APIs page", () => {
  beforeEach(() => {
    useAuthStore.setState({ role: "admin", permissions: ADMIN_PERMISSIONS, canWrite: true, initialized: true });
    server.use(
      http.get("/api/api-keys/", () => HttpResponse.json([initial])),
      http.get("/api/model-sources/", () => HttpResponse.json({ sources: [
        createModelSource(), createModelSource({ id: "src_grok", name: "Grok" }),
        createModelSource({ id: "src_cursor", name: "Cursor", kind: "cursor_subscription", models: [] }),
      ] })),
    );
  });

  it("adds Grok with a source-only conditional PATCH", async () => {
    const writes: unknown[] = [];
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json(initial);
    }));
    const { user, dialog } = await openEditor();
    await user.click(await within(dialog).findByRole("button", { name: "1 selected" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /Grok/ }));
    await user.keyboard("{Escape}");
    expect(within(dialog).getByText("Added assignments: Grok (src_grok)")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toEqual({ assignedSourceIds: ["src_vllm", "src_grok"], expectedSourcePolicy: expectedPolicy });
  });

  it("requires explicit confirmation before removing the last source", async () => {
    const writes: unknown[] = [];
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json(initial);
    }));
    const { user, dialog } = await openEditor();
    await user.click(await within(dialog).findByRole("button", { name: "1 selected" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /vLLM/ }));
    await user.keyboard("{Escape}");
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(writes).toHaveLength(0);
    expect(within(dialog).getByText("Removed assignments: vLLM (src_vllm)")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: "Confirm removal of the source restriction" }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toEqual({ assignedSourceIds: [], expectedSourcePolicy: expectedPolicy });
  });

  it("reviews a conflict against fresh policy and preserves concurrent assignments", async () => {
    const writes: unknown[] = [];
    const fresh = createApiKey({
      sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm", "src_other"],
      allowedModels: ["grok/new"], enforcedModel: "grok/new", isActive: false,
    });
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      if (writes.length === 1) {
        server.use(http.get("/api/api-keys/", () => HttpResponse.json([fresh])));
        return HttpResponse.json({ error: { code: "source_policy_changed", message: "Policy changed" } }, { status: 409 });
      }
      return HttpResponse.json(fresh);
    }));
    const { user, dialog } = await openEditor();
    await user.click(await within(dialog).findByRole("button", { name: "1 selected" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /Grok/ }));
    await user.keyboard("{Escape}");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    const review = await within(dialog).findByRole("button", { name: "Review updated policy" });
    expect(within(dialog).getByText("Restricted: vLLM (src_vllm), src_other")).toBeInTheDocument();
    expect(within(dialog).getByText("Allowed models: grok/new")).toBeInTheDocument();
    expect(screen.queryByText("Policy changed")).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(writes).toHaveLength(1);
    await user.click(review);
    expect(writes).toHaveLength(1);
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(2));
    expect(writes[1]).toEqual({ assignedSourceIds: ["src_vllm", "src_other", "src_grok"], expectedSourcePolicy: {
      sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm", "src_other"],
      allowedModels: ["grok/new"], enforcedModel: "grok/new", isActive: false,
    } });
  });

  it("assigns Cursor explicitly when creating a key with all models", async () => {
    const user = userEvent.setup();
    const writes: unknown[] = [];
    server.use(http.post("/api/api-keys/", async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json(createApiKeyCreateResponse({ sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_cursor"] }));
    }));
    renderWithProviders(<ApisPage />);
    await user.click(await screen.findByRole("button", { name: "Create API Key" }));
    const form = within(await screen.findByRole("dialog", { name: "Create API key" }));
    await user.type(form.getByLabelText("Name"), "Cursor key");
    expect(form.getByText('"All models" does not assign sources.')).toBeInTheDocument();
    expect(form.getByText("For Cursor or managed Grok, select the corresponding source.")).toBeInTheDocument();
    await user.click(await form.findByRole("button", { name: "No sources assigned" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /Cursor/ }));
    await user.keyboard("{Escape}");
    await user.click(form.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toMatchObject({ name: "Cursor key", assignedSourceIds: ["src_cursor"] });
    expect(writes[0]).not.toHaveProperty("allowedModels");
  });

  it("warns about narrowing the source list and saves Cursor with a conditional PATCH", async () => {
    const unrestricted = createApiKey({ allowedModels: null });
    const writes: unknown[] = [];
    server.use(
      http.get("/api/api-keys/", () => HttpResponse.json([unrestricted])),
      http.patch("/api/api-keys/:id", async ({ request }) => {
        writes.push(await request.json());
        return HttpResponse.json({ ...unrestricted, sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_cursor"] });
      }),
    );
    const { user, dialog } = await openEditor();
    expect(await within(dialog).findByText('"All models" does not assign sources.')).toBeInTheDocument();
    expect(within(dialog).getByText("Current source scope: No assignments. Cursor and managed Grok are unavailable.")).toBeInTheDocument();
    await user.click(await within(dialog).findByRole("button", { name: "No sources assigned" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /Cursor/ }));
    await user.keyboard("{Escape}");
    expect(within(dialog).getByText("Proposed source scope: Restricted: Cursor (src_cursor)")).toBeInTheDocument();
    expect(within(dialog).getByText("Only the selected sources will be available.")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).toEqual({ assignedSourceIds: ["src_cursor"], expectedSourcePolicy: {
      sourceAssignmentScopeEnabled: false, assignedSourceIds: [], allowedModels: null,
      enforcedModel: unrestricted.enforcedModel, isActive: unrestricted.isActive,
    } });
  });


  it("invalidates a clear confirmation after a scope conflict", async () => {
    const writes: unknown[] = [];
    const fresh = createApiKey({ sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm"], isActive: false });
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      if (writes.length === 1) {
        server.use(http.get("/api/api-keys/", () => HttpResponse.json([fresh])));
        return HttpResponse.json({ error: { code: "source_policy_changed", message: "Policy changed" } }, { status: 409 });
      }
      return HttpResponse.json(fresh);
    }));
    const { user, dialog } = await openEditor();
    await user.click(await within(dialog).findByRole("button", { name: "1 selected" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /vLLM/ }));
    await user.keyboard("{Escape}");
    const clearLabel = "Confirm removal of the source restriction";
    await user.click(within(dialog).getByRole("checkbox", { name: clearLabel }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await user.click(await within(dialog).findByRole("button", { name: "Review updated policy" }));
    expect(within(dialog).getByRole("checkbox", { name: clearLabel })).not.toBeChecked();
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(writes).toHaveLength(1);
    await user.click(within(dialog).getByRole("checkbox", { name: clearLabel }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(2));
    expect(writes[1]).toEqual({ assignedSourceIds: [], expectedSourcePolicy: { ...expectedPolicy, isActive: false } });
  });

  it("does not write assignments or a precondition for an untouched source scope", async () => {
    const writes: unknown[] = [];
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json(initial);
    }));
    const { user, dialog } = await openEditor();
    await user.clear(within(dialog).getByLabelText("Name"));
    await user.type(within(dialog).getByLabelText("Name"), "Updated key");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0]).not.toHaveProperty("assignedSourceIds");
    expect(writes[0]).not.toHaveProperty("expectedSourcePolicy");
  });


  it("blocks stale writes when the conflict refresh fails and retries only the read", async () => {
    const writes: unknown[] = [];
    const fresh = createApiKey({ sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_other"] });
    server.use(http.patch("/api/api-keys/:id", async ({ request }) => {
      writes.push(await request.json());
      server.use(http.get("/api/api-keys/", () => new HttpResponse(null, { status: 503 })));
      return HttpResponse.json({ error: { code: "source_policy_changed", message: "Policy changed" } }, { status: 409 });
    }));
    const { user, dialog } = await openEditor();
    await user.click(await within(dialog).findByRole("button", { name: "1 selected" }));
    await user.click(screen.getByRole("menuitemcheckbox", { name: /Grok/ }));
    await user.keyboard("{Escape}");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    const retry = await within(dialog).findByRole("button", { name: "Could not load current key. Retry refresh" });
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
    server.use(http.get("/api/api-keys/", () => HttpResponse.json([fresh])));
    await user.click(retry);
    await user.click(await within(dialog).findByRole("button", { name: "Review updated policy" }));
    expect(within(dialog).getByText("Proposed source scope: Restricted: src_other, Grok (src_grok)")).toBeInTheDocument();
    expect(writes).toHaveLength(1);
  });

});
