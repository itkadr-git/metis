import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "@/test/utils";
import {
  CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
  GEMINI_SUBSCRIPTION_BASE_URL,
  GROK_SUBSCRIPTION_BASE_URL,
} from "@/features/model-sources/schemas";
import type { ModelSource } from "@/features/model-sources/schemas";

import { ModelSourceEditDialog } from "./model-source-edit-dialog";

function createModelSource(overrides: Partial<ModelSource> = {}): ModelSource {
  return {
    id: "src_1",
    name: "vllm-local",
    kind: "openai_compatible",
    baseUrl: "http://127.0.0.1:8000/v1",
    isEnabled: true,
    healthStatus: "unknown",
    supportsChatCompletions: true,
    supportsResponses: false,
    supportsAudioTranscriptions: false,
    supportsEmbeddings: false,
    supportsDecisions: false,
    supportsSystemone: false,
    timeoutSeconds: null,
    maxConcurrency: null,
    createdAt: "2026-07-03T00:00:00Z",
    updatedAt: "2026-07-03T00:00:00Z",
    models: [
      {
        id: 1,
        sourceId: "src_1",
        model: "Qwen/Qwen3.6-27B-FP8",
        displayName: "Qwen/Qwen3.6-27B-FP8",
        contextWindow: 32768,
        maxOutputTokens: 4096,
        supportsStreaming: true,
        supportsTools: true,
        supportsVision: false,
        inputPer1M: 0.5,
        cachedInputPer1M: null,
        outputPer1M: 1.5,
        audioPerMinute: null,
        rawMetadataJson: null,
        isEnabled: true,
        createdAt: "2026-07-03T00:00:00Z",
        updatedAt: "2026-07-03T00:00:00Z",
      },
    ],
    ...overrides,
  };
}


function createGrokModelSource(overrides: Partial<ModelSource> = {}): ModelSource {
  const base = createModelSource();
  return {
    ...base,
    kind: "grok_subscription",
    name: "grok-sub",
    baseUrl: GROK_SUBSCRIPTION_BASE_URL,
    supportsChatCompletions: false,
    supportsResponses: true,
    models: [
      {
        ...base.models[0],
        model: "grok/beta-coder",
        displayName: "grok/beta-coder",
        supportsTools: false,
        inputPer1M: null,
        outputPer1M: null,
        rawMetadataJson: '{"upstream_model":"grok-code-fast-1"}',
      },
    ],
    ...overrides,
  };
}

function createCursorModelSource(overrides: Partial<ModelSource> = {}): ModelSource {
  const base = createModelSource();
  return {
    ...base,
    kind: "cursor_subscription",
    name: "cursor-sub",
    baseUrl: CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
    supportsChatCompletions: false,
    supportsResponses: true,
    models: [
      {
        ...base.models[0],
        model: "cursor/composer-fast-1",
        displayName: "cursor/composer-fast-1",
        supportsTools: false,
        inputPer1M: null,
        outputPer1M: null,
        rawMetadataJson: '{"upstream_model":"composer-fast-1"}',
      },
    ],
    ...overrides,
  };
}

describe("ModelSourceEditDialog", () => {
  it("prefills existing fields including pricing and models", () => {
    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByLabelText("Name")).toHaveValue("vllm-local");
    expect(screen.getByLabelText("Base URL")).toHaveValue("http://127.0.0.1:8000/v1");
    expect(screen.getByDisplayValue("Qwen/Qwen3.6-27B-FP8")).toBeInTheDocument();
    expect(screen.getByDisplayValue("0.5")).toBeInTheDocument();
    expect(screen.getByDisplayValue("1.5")).toBeInTheDocument();
  });

  it("submits edited pricing and omits blank api key", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const outputPrice = screen.getByDisplayValue("1.5");
    await user.clear(outputPrice);
    await user.type(outputPrice, "2.25");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [sourceId, payload] = onSubmit.mock.calls[0];
    expect(sourceId).toBe("src_1");
    expect("apiKey" in payload).toBe(false);
    expect(payload.models).toHaveLength(1);
    expect(payload.models[0]).toMatchObject({
      model: "Qwen/Qwen3.6-27B-FP8",
      inputPer1M: 0.5,
      outputPer1M: 2.25,
    });
    expect(payload.supportsAudioTranscriptions).toBe(false);
    expect(payload.supportsEmbeddings).toBe(false);
  });

  it("carries an enabled embeddings capability through submit", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createModelSource({ supportsEmbeddings: true })}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [, payload] = onSubmit.mock.calls[0];
    expect(payload.supportsEmbeddings).toBe(true);
  });

  it("carries enabled decision capabilities through submit", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createModelSource({ supportsDecisions: true, supportsSystemone: true })}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [, payload] = onSubmit.mock.calls[0];
    expect(payload.supportsDecisions).toBe(true);
    expect(payload.supportsSystemone).toBe(true);
  });

  it("preserves disabled model rows during edits", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createModelSource({
      models: [
        {
          ...createModelSource().models[0],
          model: "enabled-model",
          displayName: "enabled-model",
          isEnabled: true,
          contextWindow: 2048,
          supportsVision: true,
        },
        {
          ...createModelSource().models[0],
          id: 2,
          model: "disabled-model",
          displayName: "disabled-model",
          isEnabled: false,
          contextWindow: 4096,
          supportsVision: false,
        },
      ],
    });

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const outputPrice = screen.getByDisplayValue("1.5");
    await user.clear(outputPrice);
    await user.type(outputPrice, "2.0");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    expect(onSubmit.mock.calls[0][1].models).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          model: "enabled-model",
          isEnabled: true,
          contextWindow: 2048,
          outputPer1M: 2,
          supportsVision: true,
        }),
        expect.objectContaining({
          model: "disabled-model",
          isEnabled: false,
          contextWindow: 4096,
          outputPer1M: 2,
          supportsVision: false,
        }),
      ]),
    );
  });

  it("omits model rows when only source-level fields changed", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createModelSource({
      models: [
        {
          ...createModelSource().models[0],
          model: "m-one",
          displayName: "m-one",
          contextWindow: 2048,
          outputPer1M: 1.0,
        },
        {
          ...createModelSource().models[0],
          id: 2,
          model: "m-two",
          displayName: "m-two",
          contextWindow: 4096,
          outputPer1M: 2.0,
        },
      ],
    });

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.clear(screen.getByLabelText("Name"));
    await user.type(screen.getByLabelText("Name"), "vllm-local-updated");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const payload = onSubmit.mock.calls[0][1];
    expect(payload.name).toBe("vllm-local-updated");
    expect(payload.models).toBeUndefined();
  });

  it("prefills and submits the audio per-minute rate", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createModelSource();
    source.models[0].audioPerMinute = 0.3;

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const audioPrice = screen.getByDisplayValue("0.3");
    await user.clear(audioPrice);
    await user.type(audioPrice, "0.45");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    expect(onSubmit.mock.calls[0][1].models[0].audioPerMinute).toBe(0.45);
  });

  it("toggles reasoning support via raw metadata while keeping other keys", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createModelSource();
    source.models[0].rawMetadataJson = '{"custom_key": "kept"}';

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    expect(screen.getByRole("checkbox", { name: "Reasoning" })).not.toBeChecked();
    await user.click(screen.getByRole("checkbox", { name: "Reasoning" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const rawMetadata = JSON.parse(onSubmit.mock.calls[0][1].models[0].rawMetadataJson);
    expect(rawMetadata).toEqual({
      custom_key: "kept",
      supports_reasoning: true,
      supported_reasoning_levels: ["low", "medium", "high"],
      default_reasoning_level: "medium",
    });
  });

  it("prefills the reasoning toggle from raw metadata", () => {
    const source = createModelSource();
    source.models[0].rawMetadataJson = JSON.stringify({
      supports_reasoning: true,
      supported_reasoning_levels: [
        { effort: "none", description: "disable chain of thought" },
        "provider-specific",
        "ultra",
      ],
      default_reasoning_level: "provider-specific",
    });

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByRole("checkbox", { name: "Reasoning" })).toBeChecked();
    expect(screen.getByLabelText("Supported reasoning efforts")).toHaveValue(
      "none, provider-specific, ultra",
    );
    expect(screen.getByRole("combobox", { name: "Default reasoning effort" })).toHaveTextContent(
      "provider-specific",
    );
  });

  it("keeps arbitrary reasoning efforts and renormalizes a stale default", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createModelSource();
    source.models[0].rawMetadataJson = JSON.stringify({
      supports_reasoning: true,
      supported_reasoning_levels: ["none", "provider-specific", "ultra"],
      default_reasoning_level: "provider-specific",
    });

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const reasoningEfforts = screen.getByLabelText("Supported reasoning efforts");
    await user.clear(reasoningEfforts);
    await user.type(reasoningEfforts, "none, custom-tier");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const rawMetadata = JSON.parse(onSubmit.mock.calls[0][1].models[0].rawMetadataJson);
    expect(rawMetadata).toEqual({
      supports_reasoning: true,
      supported_reasoning_levels: ["none", "custom-tier"],
      default_reasoning_level: "none",
    });
  });

  it("sends the api key only when the field is filled", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.type(screen.getByLabelText("Upstream API key"), "sk-new-token");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    expect(onSubmit.mock.calls[0][1].apiKey).toBe("sk-new-token");
  });

  it("shows the stored kind read-only with the fixed endpoint and mapping", () => {
    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createGrokModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    const kind = screen.getByLabelText("Source type");
    expect(kind).toHaveValue("Grok subscription");
    expect(kind).toBeDisabled();

    const baseUrl = screen.getByTestId("grok-base-url-input");
    expect(baseUrl).toHaveValue(GROK_SUBSCRIPTION_BASE_URL);
    expect(baseUrl).toHaveAttribute("readonly");
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByTestId("grok-model-mappings-input")).toHaveValue(
      "grok/beta-coder=grok-code-fast-1",
    );
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Chat completions" })).toBeDisabled();
  });

  it("sends updated grok mappings without an api key and preserves metadata", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createGrokModelSource();
    source.models[0].rawMetadataJson = '{"upstream_model":"old-upstream","custom_key":"kept"}';

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const mappings = screen.getByTestId("grok-model-mappings-input");
    await user.clear(mappings);
    await user.type(mappings, "grok/beta-coder=grok-code-fast-1");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [sourceId, payload] = onSubmit.mock.calls[0];
    expect(sourceId).toBe("src_1");
    expect("apiKey" in payload).toBe(false);
    expect("kind" in payload).toBe(false);
    expect(payload.models).toHaveLength(1);
    expect(payload.models[0]).toMatchObject({
      model: "grok/beta-coder",
      supportsStreaming: true,
    });
    expect(JSON.parse(payload.models[0].rawMetadataJson)).toEqual({
      upstream_model: "grok-code-fast-1",
      custom_key: "kept",
    });
    expect(payload.supportsResponses).toBe(true);
    expect(payload.supportsChatCompletions).toBe(false);
    expect(payload.supportsEmbeddings).toBe(false);
  });

  it("adds a new mapped model row through the grok mapping editor", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createGrokModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.type(
      screen.getByTestId("grok-model-mappings-input"),
      "\ngrok/vision-x=grok-vision-4",
    );
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [, payload] = onSubmit.mock.calls[0];
    expect(payload.models).toHaveLength(2);
    expect(payload.models[1]).toMatchObject({
      model: "grok/vision-x",
      displayName: "grok/vision-x",
      supportsStreaming: true,
      isEnabled: true,
    });
    expect(JSON.parse(payload.models[1].rawMetadataJson)).toEqual({
      upstream_model: "grok-vision-4",
    });
  });

  it("shows the stored cursor kind with the editable endpoint and mapping", () => {
    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createCursorModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    const kind = screen.getByLabelText("Source type");
    expect(kind).toHaveValue("Cursor subscription");
    expect(kind).toBeDisabled();

    const baseUrl = screen.getByTestId("cursor-base-url-input");
    expect(baseUrl).toHaveValue(CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL);
    expect(baseUrl).not.toHaveAttribute("readonly");
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByTestId("cursor-model-mappings-input")).toHaveValue(
      "cursor/composer-fast-1=composer-fast-1",
    );
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Responses" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Streaming" })).not.toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Chat completions" })).toBeDisabled();
  });

  it("re-points cursor mappings and keeps the streaming toggle on rebuilt rows", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createCursorModelSource({
      models: [
        {
          ...createModelSource().models[0],
          model: "cursor/composer-fast-1",
          displayName: "cursor/composer-fast-1",
          supportsStreaming: false,
          rawMetadataJson: '{"upstream_model":"old-upstream","custom_key":"kept"}',
        },
      ],
    });

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={source}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    const mappings = screen.getByTestId("cursor-model-mappings-input");
    await user.clear(mappings);
    await user.type(mappings, "cursor/composer-fast-1=composer-fast-1");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [sourceId, payload] = onSubmit.mock.calls[0];
    expect(sourceId).toBe("src_1");
    expect("apiKey" in payload).toBe(false);
    expect("kind" in payload).toBe(false);
    expect(payload.models).toHaveLength(1);
    // The streaming flag follows the operator toggle, which mirrors the
    // stored row (false here) -- never the Grok force-streaming default.
    expect(payload.models[0]).toMatchObject({
      model: "cursor/composer-fast-1",
      supportsStreaming: false,
    });
    expect(JSON.parse(payload.models[0].rawMetadataJson)).toEqual({
      upstream_model: "composer-fast-1",
      custom_key: "kept",
    });
  });

  it("edits gemini mappings without losing metadata or changing the pinned endpoint", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const source = createCursorModelSource({
      kind: "gemini_subscription",
      name: "gemini-sub",
      baseUrl: GEMINI_SUBSCRIPTION_BASE_URL,
      models: [
        {
          ...createModelSource().models[0],
          model: "gemini/flash-latest",
          displayName: "gemini/flash-latest",
          supportsStreaming: false,
          rawMetadataJson: '{"upstream_model":"old-upstream","custom_key":"kept"}',
        },
      ],
    });
    renderWithProviders(
      <ModelSourceEditDialog open busy={false} source={source} onOpenChange={vi.fn()} onSubmit={onSubmit} />,
    );

    expect(screen.getByLabelText("Source type")).toHaveValue("Gemini subscription");
    expect(screen.getByTestId("gemini-base-url-input")).toHaveAttribute("readonly");
    expect(screen.queryByLabelText("Upstream API key")).not.toBeInTheDocument();
    expect(screen.getByTestId("gemini-model-mappings-input")).toHaveValue("gemini/flash-latest=old-upstream");
    expect(screen.getByRole("checkbox", { name: "Streaming" })).not.toBeDisabled();

    const mappings = screen.getByTestId("gemini-model-mappings-input");
    await user.clear(mappings);
    await user.type(mappings, "gemini/flash-latest=gemini-2.5-flash");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const [, payload] = onSubmit.mock.calls[0];
    expect("apiKey" in payload).toBe(false);
    expect("kind" in payload).toBe(false);
    expect(payload.baseUrl).toBe(GEMINI_SUBSCRIPTION_BASE_URL);
    expect(payload.models[0].supportsStreaming).toBe(false);
    expect(JSON.parse(payload.models[0].rawMetadataJson)).toEqual({
      upstream_model: "gemini-2.5-flash",
      custom_key: "kept",
    });
  });

  it("keeps grok rows untouched when only source-level fields change", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    renderWithProviders(
      <ModelSourceEditDialog
        open
        busy={false}
        source={createGrokModelSource()}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    await user.clear(screen.getByLabelText("Name"));
    await user.type(screen.getByLabelText("Name"), "grok-sub-renamed");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    const [, payload] = onSubmit.mock.calls[0];
    expect(payload.name).toBe("grok-sub-renamed");
    expect(payload.models).toBeUndefined();
  });
});
