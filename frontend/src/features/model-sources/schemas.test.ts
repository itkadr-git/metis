import { describe, expect, it } from "vitest";

import {
  GEMINI_SUBSCRIPTION_BASE_URL,
  MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
  GROK_SUBSCRIPTION_BASE_URL,
  MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
  MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
  ModelSourceCreateRequestSchema,
  ModelSourceSchema,
  ModelSourcesResponseSchema,
  ModelSourceUpdateRequestSchema,
} from "@/features/model-sources/schemas";

const ISO = "2026-01-01T00:00:00+00:00";

const BASE_SOURCE = {
  id: "src_vllm",
      name: "vLLM",
      kind: "openai_compatible",
      baseUrl: "http://localhost:8000/v1",
      isEnabled: true,
      healthStatus: "unknown",
      supportsChatCompletions: true,
      supportsResponses: false,
      supportsAudioTranscriptions: true,
      supportsEmbeddings: true,
      timeoutSeconds: null,
      maxConcurrency: null,
      createdAt: ISO,
      updatedAt: ISO,
      models: [
        {
          id: 1,
          sourceId: "src_vllm",
          model: "local-coder",
          displayName: "Local Coder",
          contextWindow: 8192,
          maxOutputTokens: 1024,
          supportsStreaming: true,
          supportsTools: true,
          supportsVision: false,
          inputPer1M: null,
          cachedInputPer1M: null,
          outputPer1M: null,
          rawMetadataJson: null,
          isEnabled: true,
          createdAt: ISO,
          updatedAt: ISO,
        },
  ],
};

describe("ModelSourceSchema", () => {
  it("parses model source payload", () => {
    const parsed = ModelSourceSchema.parse(BASE_SOURCE);

    expect(parsed.id).toBe("src_vllm");
    expect(parsed.supportsAudioTranscriptions).toBe(true);
    expect(parsed.supportsEmbeddings).toBe(true);
    expect(parsed.models[0].model).toBe("local-coder");
  });

  it("defaults supportsEmbeddings to false when the field is absent", () => {
    const withoutEmbeddings: Record<string, unknown> = { ...BASE_SOURCE };
    delete withoutEmbeddings.supportsEmbeddings;

    const parsed = ModelSourceSchema.parse(withoutEmbeddings);

    expect(parsed.supportsEmbeddings).toBe(false);
  });

  it("defaults the decision capabilities to false when absent", () => {
    const parsed = ModelSourceSchema.parse(BASE_SOURCE);

    expect(parsed.supportsDecisions).toBe(false);
    expect(parsed.supportsSystemone).toBe(false);
  });

  it("parses enabled decision capabilities independently", () => {
    const parsed = ModelSourceSchema.parse({ ...BASE_SOURCE, supportsDecisions: true, supportsSystemone: false });

    expect(parsed.supportsDecisions).toBe(true);
    expect(parsed.supportsSystemone).toBe(false);
  });
});

describe("ModelSourcesResponseSchema", () => {
  it("defaults sources to an empty list", () => {
    const parsed = ModelSourcesResponseSchema.parse({});

    expect(parsed.sources).toEqual([]);
  });
});

describe("ModelSourceCreateRequestSchema", () => {
  it("accepts OpenAI-compatible source creation payload", () => {
    const parsed = ModelSourceCreateRequestSchema.parse({
      name: "DeepSeek",
      baseUrl: "https://api.deepseek.com/v1",
      apiKey: "secret",
      supportsChatCompletions: true,
      supportsResponses: true,
      supportsAudioTranscriptions: true,
      supportsEmbeddings: true,
      models: [{ model: "deepseek-v4-flash" }],
    });

    expect(parsed.supportsAudioTranscriptions).toBe(true);
    expect(parsed.supportsEmbeddings).toBe(true);
    expect(parsed.models[0].model).toBe("deepseek-v4-flash");
  });
});

describe("ModelSourceUpdateRequestSchema", () => {
  it("accepts disabling a source", () => {
    const parsed = ModelSourceUpdateRequestSchema.parse({
      isEnabled: false,
    });

    expect(parsed.isEnabled).toBe(false);
  });
});

describe("ModelSourceCreateRequestSchema kind", () => {
  it("defaults the kind to openai_compatible", () => {
    const parsed = ModelSourceCreateRequestSchema.parse({
      name: "DeepSeek",
      baseUrl: "https://api.deepseek.com/v1",
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_OPENAI_COMPATIBLE);
  });

  it("accepts a grok_subscription create payload", () => {
    const parsed = ModelSourceCreateRequestSchema.parse({
      kind: MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
      name: "Grok",
      baseUrl: GROK_SUBSCRIPTION_BASE_URL,
      supportsResponses: true,
      models: [
        {
          model: "grok/beta-coder",
          rawMetadataJson: '{"upstream_model":"grok-code-fast-1"}',
        },
      ],
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_GROK_SUBSCRIPTION);
    expect(parsed.baseUrl).toBe(GROK_SUBSCRIPTION_BASE_URL);
    expect(parsed.models[0].model).toBe("grok/beta-coder");
    expect(parsed.models[0].rawMetadataJson).toBe('{"upstream_model":"grok-code-fast-1"}');
  });

  it("accepts a cursor_subscription create payload", () => {
    const parsed = ModelSourceCreateRequestSchema.parse({
      kind: MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
      name: "Cursor",
      baseUrl: "https://api2.cursor.sh",
      supportsResponses: true,
      models: [
        {
          model: "cursor/composer-fast-1",
          rawMetadataJson: '{"upstream_model":"composer-fast-1"}',
        },
      ],
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION);
    expect(parsed.models[0].model).toBe("cursor/composer-fast-1");
    expect(parsed.models[0].rawMetadataJson).toBe('{"upstream_model":"composer-fast-1"}');
  });

  it("accepts a gemini_subscription create payload", () => {
    const parsed = ModelSourceCreateRequestSchema.parse({
      kind: MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
      name: "Gemini",
      baseUrl: GEMINI_SUBSCRIPTION_BASE_URL,
      supportsResponses: true,
      models: [
        {
          model: "gemini/flash-latest",
          rawMetadataJson: '{"upstream_model":"gemini-2.5-flash"}',
        },
      ],
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION);
    expect(parsed.baseUrl).toBe(GEMINI_SUBSCRIPTION_BASE_URL);
    expect(parsed.models[0].rawMetadataJson).toBe('{"upstream_model":"gemini-2.5-flash"}');
  });

  it("rejects unknown kinds", () => {
    expect(() =>
      ModelSourceCreateRequestSchema.parse({
        kind: "vertex_ai",
        name: "Vertex",
        baseUrl: "https://aiplatform.googleapis.com/v1",
      }),
    ).toThrow();
  });
});

describe("ModelSourceUpdateRequestSchema kind", () => {
  it("accepts an update without a kind", () => {
    const parsed = ModelSourceUpdateRequestSchema.parse({ isEnabled: false });

    expect(parsed.kind).toBeUndefined();
    expect(parsed.isEnabled).toBe(false);
  });

  it("accepts the stored kind echoed back", () => {
    const parsed = ModelSourceUpdateRequestSchema.parse({
      kind: MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
      name: "Grok",
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_GROK_SUBSCRIPTION);
  });

  it("rejects unknown kinds", () => {
    expect(() =>
      ModelSourceUpdateRequestSchema.parse({ kind: "bedrock" }),
    ).toThrow();
  });
});

describe("ModelSourceSchema kind", () => {
  it("parses a grok_subscription source row with its mapping metadata", () => {
    const parsed = ModelSourceSchema.parse({
      ...BASE_SOURCE,
      id: "src_grok",
      kind: MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
      baseUrl: GROK_SUBSCRIPTION_BASE_URL,
      supportsChatCompletions: false,
      supportsResponses: true,
      models: [
        {
          ...BASE_SOURCE.models[0],
          id: 2,
          sourceId: "src_grok",
          model: "grok/beta-coder",
          rawMetadataJson: '{"upstream_model":"grok-code-fast-1"}',
        },
      ],
    });

    expect(parsed.kind).toBe(MODEL_SOURCE_KIND_GROK_SUBSCRIPTION);
    expect(parsed.models[0].model).toBe("grok/beta-coder");
  });
});
