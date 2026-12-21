import { describe, expect, it } from "vitest";

import type { ModelSource } from "@/features/model-sources/schemas";
import { GROK_SUBSCRIPTION_BASE_URL } from "@/features/model-sources/schemas";

import {
  cursorModelInputsFromForm,
  draftFromSource,
  formatCursorModelMappings,
  formatGeminiModelMappings,
  formatGrokModelMappings,
  geminiModelInputsFromForm,
  grokModelInputsFromForm,
  grokUpstreamModelFromMetadata,
  hasNoDuplicateCursorPublicIds,
  hasNoDuplicateGeminiPublicIds,
  hasNoDuplicateGrokPublicIds,
  initialCursorModelSourceDraft,
  initialGeminiModelSourceDraft,
  initialGrokModelSourceDraft,
  isValidCursorModelMappings,
  isValidGeminiModelMappings,
  isValidGrokModelMappings,
  mergeGrokUpstreamMetadata,
  mergeReasoningMetadata,
  parseCursorModelMappings,
  parseGeminiModelMappings,
  parseGrokModelMappings,
  parseReasoningEffortsInput,
  withGrokUpstreamMetadata,
} from "./model-source-form";
import {
  CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
  GEMINI_SUBSCRIPTION_BASE_URL,
} from "@/features/model-sources/schemas";

function createGrokSource(overrides: Partial<ModelSource> = {}): ModelSource {
  return {
    id: "src_grok",
    name: "Grok",
    kind: "grok_subscription",
    baseUrl: GROK_SUBSCRIPTION_BASE_URL,
    isEnabled: true,
    healthStatus: "unknown",
    supportsChatCompletions: false,
    supportsResponses: true,
    supportsAudioTranscriptions: false,
    supportsEmbeddings: false,
    supportsDecisions: false,
    supportsSystemone: false,
    timeoutSeconds: null,
    maxConcurrency: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    models: [
      {
        id: 1,
        sourceId: "src_grok",
        model: "grok/beta-coder",
        displayName: "grok/beta-coder",
        contextWindow: null,
        maxOutputTokens: null,
        supportsStreaming: true,
        supportsTools: false,
        supportsVision: false,
        inputPer1M: null,
        cachedInputPer1M: null,
        outputPer1M: null,
        audioPerMinute: null,
        rawMetadataJson: '{"upstream_model":"grok-code-fast-1"}',
        isEnabled: true,
        createdAt: "2026-01-01T00:00:00Z",
        updatedAt: "2026-01-01T00:00:00Z",
      },
    ],
    ...overrides,
  };
}

describe("model-source-form reasoning effort normalization", () => {
  it("trims whitespace and preserves casing for effort values", () => {
    expect(parseReasoningEffortsInput("  Ultra,   xhigh , low  ")).toEqual([
      "Ultra",
      "xhigh",
      "low",
    ]);
  });

  it("preserves casing for declared default reasoning effort", () => {
    const metadata = mergeReasoningMetadata(
      null,
      true,
      ["Ultra", "provider-specific", "xhigh"],
      "  provider-specific  ",
    );
    const parsed = JSON.parse(metadata ?? "{}");

    expect(parsed.supported_reasoning_levels).toEqual(["Ultra", "provider-specific", "xhigh"]);
    expect(parsed.default_reasoning_level).toBe("provider-specific");
  });
});

describe("grok model mapping parsing", () => {
  it("parses one grok/public-id=upstream pair per line", () => {
    expect(parseGrokModelMappings("grok/beta-coder=grok-code-fast-1\n\n grok/vision-x = grok-vision-4 ")).toEqual([
      { publicId: "grok/beta-coder", upstreamModel: "grok-code-fast-1" },
      { publicId: "grok/vision-x", upstreamModel: "grok-vision-4" },
    ]);
  });

  it("skips lines that are not valid mappings", () => {
    const invalid = [
      "beta-coder=grok-code-fast-1", // missing the grok/ prefix
      "grok/=upstream", // empty slug
      "grok/-bad-slug=upstream", // slug starts with a separator
      "grok/beta-coder=", // empty upstream id
      "grok/beta-coder", // no separator
    ];
    for (const value of invalid) {
      expect(parseGrokModelMappings(value)).toEqual([]);
      expect(isValidGrokModelMappings(value)).toBe(false);
    }
  });

  it("validates complete mapping lists and rejects duplicates", () => {
    expect(isValidGrokModelMappings("grok/a=up-1\ngrok/b=up-2")).toBe(true);
    expect(isValidGrokModelMappings("grok/a=up-1\nbroken")).toBe(false);
    expect(hasNoDuplicateGrokPublicIds("grok/a=up-1\ngrok/a=up-2")).toBe(false);
    expect(hasNoDuplicateGrokPublicIds("grok/a=up-1\ngrok/b=up-2")).toBe(true);
  });

  it("reads the upstream id from raw metadata", () => {
    expect(grokUpstreamModelFromMetadata('{"upstream_model":"grok-code-fast-1","x":1}')).toBe(
      "grok-code-fast-1",
    );
    expect(grokUpstreamModelFromMetadata('{"other":"key"}')).toBeNull();
    expect(grokUpstreamModelFromMetadata("not-json")).toBeNull();
    expect(grokUpstreamModelFromMetadata(null)).toBeNull();
  });

  it("merges upstream_model while keeping other metadata keys", () => {
    expect(
      mergeGrokUpstreamMetadata('{"upstream_model":"stale","custom":true}', "fresh"),
    ).toBe('{"upstream_model":"fresh","custom":true}');
    expect(mergeGrokUpstreamMetadata(null, "fresh")).toBe('{"upstream_model":"fresh"}');
    expect(mergeGrokUpstreamMetadata("not-json", "fresh")).toBe('{"upstream_model":"fresh"}');
  });
});

describe("grok model inputs", () => {
  const draft = { ...initialGrokModelSourceDraft, contextWindow: "131072", inputPer1M: "0.2" };

  it("builds public-id rows with the mandatory upstream metadata", () => {
    const inputs = grokModelInputsFromForm(
      { models: "grok/beta-coder=grok-code-fast-1\ngrok/vision-x=grok-vision-4" },
      draft,
    );

    expect(inputs).toHaveLength(2);
    expect(inputs[0]).toMatchObject({
      model: "grok/beta-coder",
      displayName: "grok/beta-coder",
      supportsStreaming: true,
      contextWindow: 131072,
      inputPer1M: 0.2,
      isEnabled: true,
    });
    expect(JSON.parse(inputs[0].rawMetadataJson ?? "{}")).toEqual({
      upstream_model: "grok-code-fast-1",
    });
    expect(JSON.parse(inputs[1].rawMetadataJson ?? "{}")).toEqual({
      upstream_model: "grok-vision-4",
    });
  });

  it("reuses stored metadata and enabled state of known public ids", () => {
    const inputs = grokModelInputsFromForm(
      { models: "grok/beta-coder=grok-code-fast-1" },
      draft,
      { "grok/beta-coder": '{"custom":1}' },
      { "grok/beta-coder": false },
    );

    expect(JSON.parse(inputs[0].rawMetadataJson ?? "{}")).toEqual({
      custom: 1,
      upstream_model: "grok-code-fast-1",
    });
    expect(inputs[0].isEnabled).toBe(false);
  });

  it("overlays the edited mapping onto built inputs without losing metadata", () => {
    const inputs = withGrokUpstreamMetadata(
      [
        {
          model: "grok/beta-coder",
          displayName: "grok/beta-coder",
          contextWindow: null,
          maxOutputTokens: null,
          supportsStreaming: false,
          supportsTools: false,
          supportsVision: false,
          inputPer1M: null,
          cachedInputPer1M: null,
          outputPer1M: null,
          audioPerMinute: null,
          rawMetadataJson: '{"upstream_model":"stale","custom":"kept"}',
          isEnabled: true,
        },
      ],
      [{ publicId: "grok/beta-coder", upstreamModel: "fresh" }],
    );

    expect(inputs[0].supportsStreaming).toBe(true);
    expect(JSON.parse(inputs[0].rawMetadataJson ?? "{}")).toEqual({
      upstream_model: "fresh",
      custom: "kept",
    });
  });

  it("formats stored rows back into mapping lines", () => {
    expect(formatGrokModelMappings(createGrokSource())).toBe("grok/beta-coder=grok-code-fast-1");
    const missing = createGrokSource();
    missing.models[0].rawMetadataJson = null;
    expect(formatGrokModelMappings(missing)).toBe("grok/beta-coder=");
  });
});

describe("cursor model mappings and inputs", () => {
  it("parses one cursor/public-id=upstream pair per line and rejects foreign prefixes", () => {
    expect(
      parseCursorModelMappings("cursor/composer-fast-1=composer-fast-1\n cursor/vision-x = cursor-vision-2 "),
    ).toEqual([
      { publicId: "cursor/composer-fast-1", upstreamModel: "composer-fast-1" },
      { publicId: "cursor/vision-x", upstreamModel: "cursor-vision-2" },
    ]);
    // The grok prefix belongs to the other kind and must not parse here.
    expect(parseCursorModelMappings("grok/beta-coder=grok-code-fast-1")).toEqual([]);
  });

  it("validates complete cursor mapping lists and rejects duplicates", () => {
    expect(isValidCursorModelMappings("cursor/a=up-1\ncursor/b=up-2")).toBe(true);
    expect(isValidCursorModelMappings("cursor/a=up-1\nbroken")).toBe(false);
    expect(isValidCursorModelMappings("grok/a=up-1")).toBe(false);
    expect(hasNoDuplicateCursorPublicIds("cursor/a=up-1\ncursor/a=up-2")).toBe(false);
    expect(hasNoDuplicateCursorPublicIds("cursor/a=up-1\ncursor/b=up-2")).toBe(true);
  });

  it("builds rows with the upstream metadata and the operator streaming toggle", () => {
    const draft = { ...initialCursorModelSourceDraft, supportsStreaming: false, inputPer1M: "0.1" };
    const inputs = cursorModelInputsFromForm({ models: "cursor/composer-fast-1=composer-fast-1" }, draft);
    expect(inputs).toHaveLength(1);
    expect(inputs[0]).toMatchObject({
      model: "cursor/composer-fast-1",
      displayName: "cursor/composer-fast-1",
      supportsStreaming: false,
      inputPer1M: 0.1,
      rawMetadataJson: '{"upstream_model":"composer-fast-1"}',
    });
  });

  it("round-trips stored rows through the mapping formatter", () => {
    const source = createGrokSource({
      kind: "cursor_subscription",
      baseUrl: CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
      models: [
        {
          ...createGrokSource().models[0],
          model: "cursor/composer-fast-1",
          displayName: "cursor/composer-fast-1",
          rawMetadataJson: '{"upstream_model":"composer-fast-1","supports_reasoning":true}',
        },
      ],
    });
    expect(formatCursorModelMappings(source)).toBe("cursor/composer-fast-1=composer-fast-1");
  });

  it("clamps the stored cursor draft to responses-only and keeps streaming editable", () => {
    const source = createGrokSource({
      kind: "cursor_subscription",
      baseUrl: CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
      models: [
        { ...createGrokSource().models[0], model: "cursor/composer-fast-1", supportsStreaming: false },
      ],
    });
    const draft = draftFromSource(source);
    expect(draft.supportsResponses).toBe(true);
    expect(draft.supportsChatCompletions).toBe(false);
    expect(draft.supportsEmbeddings).toBe(false);
    expect(draft.supportsStreaming).toBe(false);
  });

  it("overlays cursor mappings while keeping the operator streaming toggle", () => {
    const draft = { ...initialCursorModelSourceDraft, supportsStreaming: false };
    const inputs = cursorModelInputsFromForm({ models: "cursor/a=up-1" }, draft);
    const overlaid = withGrokUpstreamMetadata(inputs, [{ publicId: "cursor/a", upstreamModel: "up-9" }], false);
    expect(overlaid[0].supportsStreaming).toBe(false);
    expect(JSON.parse(overlaid[0].rawMetadataJson ?? "{}")).toEqual({ upstream_model: "up-9" });
    // The Grok default stays force-streaming.
    const grokInputs = grokModelInputsFromForm({ models: "grok/a=up-1" }, initialGrokModelSourceDraft);
    const grokOverlaid = withGrokUpstreamMetadata(grokInputs, [{ publicId: "grok/a", upstreamModel: "up-9" }]);
    expect(grokOverlaid[0].supportsStreaming).toBe(true);
  });
});

describe("gemini model mappings and inputs", () => {
  it("validates gemini mappings and rejects foreign prefixes and duplicates", () => {
    expect(parseGeminiModelMappings("gemini/flash-latest=gemini-2.5-flash")).toEqual([
      { publicId: "gemini/flash-latest", upstreamModel: "gemini-2.5-flash" },
    ]);
    expect(parseGeminiModelMappings("cursor/a=upstream")).toEqual([]);
    expect(isValidGeminiModelMappings("gemini/a=one\ngemini/b=two")).toBe(true);
    expect(isValidGeminiModelMappings("gemini/a=one\nbroken")).toBe(false);
    expect(hasNoDuplicateGeminiPublicIds("gemini/a=one\ngemini/a=two")).toBe(false);
  });

  it("builds and round-trips rows while keeping streaming editable", () => {
    const draft = { ...initialGeminiModelSourceDraft, supportsStreaming: false };
    const inputs = geminiModelInputsFromForm({ models: "gemini/flash-latest=gemini-2.5-flash" }, draft);
    expect(inputs[0]).toMatchObject({
      model: "gemini/flash-latest",
      supportsStreaming: false,
      rawMetadataJson: '{"upstream_model":"gemini-2.5-flash"}',
    });
    const source = createGrokSource({
      kind: "gemini_subscription",
      baseUrl: GEMINI_SUBSCRIPTION_BASE_URL,
      supportsChatCompletions: true,
      models: [{ ...createGrokSource().models[0], ...inputs[0], id: 1 }],
    });
    expect(formatGeminiModelMappings(source)).toBe("gemini/flash-latest=gemini-2.5-flash");
    expect(draftFromSource(source)).toMatchObject({
      supportsChatCompletions: false,
      supportsResponses: true,
      supportsStreaming: false,
    });
  });
});

describe("grok draft defaults", () => {
  it("pins the Responses-streaming-only capability set", () => {
    expect(initialGrokModelSourceDraft).toMatchObject({
      supportsChatCompletions: false,
      supportsResponses: true,
      supportsAudioTranscriptions: false,
      supportsEmbeddings: false,
      supportsDecisions: false,
      supportsSystemone: false,
      supportsStreaming: true,
    });
  });
});
