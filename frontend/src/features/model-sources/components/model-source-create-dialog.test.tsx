import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "@/test/utils";
import {
  CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
  GEMINI_SUBSCRIPTION_BASE_URL,
  GROK_SUBSCRIPTION_BASE_URL,
} from "@/features/model-sources/schemas";

import { ModelSourceCreateDialog } from "./model-source-create-dialog";

function renderCreateDialog() {
  const onSubmit = vi.fn().mockResolvedValue(undefined);
  const onOpenChange = vi.fn();
  renderWithProviders(
    <ModelSourceCreateDialog open busy={false} onOpenChange={onOpenChange} onSubmit={onSubmit} />,
  );
  return { onSubmit, onOpenChange };
}

type User = ReturnType<typeof userEvent.setup>;

async function selectKind(user: User, label: string) {
  await user.click(screen.getByLabelText("Source type"));
  await user.click(screen.getByRole("option", { name: label }));
}

describe("ModelSourceCreateDialog", () => {
  it("creates an OpenAI-compatible source by default", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await user.type(screen.getByLabelText("Name"), "DeepSeek");
    await user.type(screen.getByLabelText("Base URL"), "https://api.deepseek.com/v1");
    await user.type(screen.getByLabelText("Models"), "deepseek-v4-flash, local-coder");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [payload] = onSubmit.mock.calls[0];
    expect(payload.kind).toBe("openai_compatible");
    expect(payload.baseUrl).toBe("https://api.deepseek.com/v1");
    expect(payload.apiKey).toBeUndefined();
    expect(payload.models.map((model: { model: string }) => model.model)).toEqual([
      "deepseek-v4-flash",
      "local-coder",
    ]);
  });

  it("locks the Grok contract in the form when the Grok kind is selected", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Grok subscription");

    const baseUrl = screen.getByTestId("grok-base-url-input");
    expect(baseUrl).toHaveValue(GROK_SUBSCRIPTION_BASE_URL);
    expect(baseUrl).toHaveAttribute("readonly");
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByTestId("grok-no-api-key-note")).toBeInTheDocument();

    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Chat completions" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Chat completions" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Embeddings" })).toBeDisabled();

    await user.type(screen.getByLabelText("Name"), "Grok");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(screen.getByText("Models Required")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("rejects a malformed grok mapping line before submit", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Grok subscription");
    await user.type(screen.getByLabelText("Name"), "Grok");
    await user.type(screen.getByTestId("grok-model-mappings-input"), "grok/beta-coder");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(screen.getByText("Each line must be grok/public-id=upstream-model-id")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("submits grok_subscription mappings without an api key", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Grok subscription");
    await user.type(screen.getByLabelText("Name"), "Grok");
    await user.type(
      screen.getByTestId("grok-model-mappings-input"),
      "grok/beta-coder=grok-code-fast-1\ngrok/vision-x=grok-vision-4",
    );
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [payload] = onSubmit.mock.calls[0];
    expect(payload.kind).toBe("grok_subscription");
    expect(payload.baseUrl).toBe(GROK_SUBSCRIPTION_BASE_URL);
    expect("apiKey" in payload).toBe(false);
    expect(payload.supportsResponses).toBe(true);
    expect(payload.supportsChatCompletions).toBe(false);
    expect(payload.supportsEmbeddings).toBe(false);
    expect(payload.models).toHaveLength(2);
    expect(payload.models[0]).toMatchObject({
      model: "grok/beta-coder",
      displayName: "grok/beta-coder",
      supportsStreaming: true,
      rawMetadataJson: '{"upstream_model":"grok-code-fast-1"}',
    });
    expect(JSON.parse(payload.models[1].rawMetadataJson)).toEqual({
      upstream_model: "grok-vision-4",
    });
  });

  it("rejects duplicate public ids in the grok mapping", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Grok subscription");
    await user.type(screen.getByLabelText("Name"), "Grok");
    await user.type(
      screen.getByTestId("grok-model-mappings-input"),
      "grok/beta-coder=one\ngrok/beta-coder=two",
    );
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(screen.getByText("Each public model id may be listed only once")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("submits cursor_subscription mappings without an api key", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Cursor subscription");
    const baseUrl = screen.getByTestId("cursor-base-url-input");
    expect(baseUrl).toHaveValue(CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL);
    expect(screen.getByTestId("cursor-no-api-key-note")).toBeInTheDocument();
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).not.toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Chat completions" })).toBeDisabled();

    // The base URL stays operator-editable per source.
    await user.clear(baseUrl);
    await user.type(baseUrl, "https://cursor-mirror.example.com");
    await user.type(screen.getByLabelText("Name"), "Cursor");
    await user.type(
      screen.getByTestId("cursor-model-mappings-input"),
      "cursor/composer-fast-1=composer-fast-1",
    );
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [payload] = onSubmit.mock.calls[0];
    expect(payload.kind).toBe("cursor_subscription");
    expect(payload.baseUrl).toBe("https://cursor-mirror.example.com");
    expect("apiKey" in payload).toBe(false);
    expect(payload.supportsResponses).toBe(true);
    expect(payload.supportsChatCompletions).toBe(false);
    expect(payload.models).toHaveLength(1);
    expect(payload.models[0]).toMatchObject({
      model: "cursor/composer-fast-1",
      displayName: "cursor/composer-fast-1",
      supportsStreaming: true,
      rawMetadataJson: '{"upstream_model":"composer-fast-1"}',
    });
  });

  it("rejects a malformed cursor mapping line before submit", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Cursor subscription");
    await user.type(screen.getByLabelText("Name"), "Cursor");
    await user.type(screen.getByTestId("cursor-model-mappings-input"), "composer-fast-1");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(screen.getByText("Each line must be cursor/public-id=upstream-model-id")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("rejects duplicate cursor public ids before submit", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Cursor subscription");
    await user.type(screen.getByLabelText("Name"), "Cursor");
    await user.type(
      screen.getByTestId("cursor-model-mappings-input"),
      "cursor/a=one\ncursor/a=two",
    );
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => {
      expect(screen.getByText("Each public model id may be listed only once")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("submits gemini_subscription mappings with a pinned endpoint and no api key", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();

    await selectKind(user, "Gemini subscription");
    expect(screen.getByTestId("gemini-base-url-input")).toHaveValue(GEMINI_SUBSCRIPTION_BASE_URL);
    expect(screen.getByTestId("gemini-base-url-input")).toHaveAttribute("readonly");
    expect(screen.getByTestId("gemini-no-api-key-note")).toBeInTheDocument();
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).not.toBeDisabled();

    await user.type(screen.getByLabelText("Name"), "Gemini");
    await user.type(screen.getByTestId("gemini-model-mappings-input"), "gemini/flash-latest=gemini-2.5-flash");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const [payload] = onSubmit.mock.calls[0];
    expect(payload.kind).toBe("gemini_subscription");
    expect(payload.baseUrl).toBe(GEMINI_SUBSCRIPTION_BASE_URL);
    expect("apiKey" in payload).toBe(false);
    expect(payload.supportsResponses).toBe(true);
    expect(payload.supportsChatCompletions).toBe(false);
    expect(payload.models[0]).toMatchObject({
      model: "gemini/flash-latest",
      supportsStreaming: true,
      rawMetadataJson: '{"upstream_model":"gemini-2.5-flash"}',
    });
  });

  it("rejects malformed and duplicate gemini mappings before submit", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderCreateDialog();
    await selectKind(user, "Gemini subscription");
    await user.type(screen.getByLabelText("Name"), "Gemini");
    await user.type(screen.getByTestId("gemini-model-mappings-input"), "gemini/a=one\ngemini/a=two");
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => {
      expect(screen.getByText("Each public model id may be listed only once")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();

    await user.clear(screen.getByTestId("gemini-model-mappings-input"));
    await user.type(screen.getByTestId("gemini-model-mappings-input"), "broken");
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => {
      expect(screen.getByText("Each line must be gemini/public-id=upstream-model-id")).toBeInTheDocument();
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("resets endpoint and models when switching kinds", async () => {
    const user = userEvent.setup();
    renderCreateDialog();

    await user.type(screen.getByLabelText("Base URL"), "https://api.example.com/v1");
    await user.type(screen.getByLabelText("Models"), "m-one, m-two");

    await selectKind(user, "Grok subscription");
    expect(screen.getByTestId("grok-base-url-input")).toHaveValue(GROK_SUBSCRIPTION_BASE_URL);
    expect(screen.getByTestId("grok-model-mappings-input")).toHaveValue("");

    await selectKind(user, "Cursor subscription");
    expect(screen.getByTestId("cursor-base-url-input")).toHaveValue(CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL);
    expect(screen.getByTestId("cursor-model-mappings-input")).toHaveValue("");

    await selectKind(user, "OpenAI-compatible");
    expect(screen.getByLabelText("Base URL")).toHaveValue("");
    expect(screen.getByLabelText("Models")).toHaveValue("");
    expect(screen.getByLabelText("Upstream API key")).toBeInTheDocument();
  });
});
