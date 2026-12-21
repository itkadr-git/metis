import { z } from "zod";

// Mirrors app/core/openai/model_registry.py: the only operator-configurable
// model source kinds. An ``openai_compatible`` source points at an arbitrary
// upstream endpoint with a source API key; a ``grok_subscription`` source is
// created against the fixed public endpoint below, without a source API key
// (Grok credentials live in provider accounts), and lists models as
// ``grok/<public-id>`` rows whose raw metadata carries ``upstream_model``.
export const MODEL_SOURCE_KIND_OPENAI_COMPATIBLE = "openai_compatible";
export const MODEL_SOURCE_KIND_GROK_SUBSCRIPTION = "grok_subscription";
// A ``cursor_subscription`` source serves one-turn text through the Agent v1
// transport: like the Grok kind it lists ``cursor/<public-id>`` rows whose
// raw metadata carries ``upstream_model``, and it stores no source API key
// (Cursor credentials live in provider accounts). Unlike the Grok kind its
// base URL is editable -- the transport pins ``api2.cursor.sh`` as the
// default and accepts an operator override.
export const MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION = "cursor_subscription";
export const MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION = "gemini_subscription";

export const MODEL_SOURCE_KINDS = [
  MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
  MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
  MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
] as const;

export const ModelSourceKindSchema = z.enum(MODEL_SOURCE_KINDS);

export type ModelSourceKind = z.infer<typeof ModelSourceKindSchema>;

export function isModelSourceKind(value: string): value is ModelSourceKind {
  return (MODEL_SOURCE_KINDS as readonly string[]).includes(value);
}

// Fixed public Grok subscription endpoint (the subscription quota lives on
// the CLI chat-proxy host): operators configure the kind, never the URL.
export const GROK_SUBSCRIPTION_BASE_URL = "https://cli-chat-proxy.grok.com/v1";

// Public exact id prefix of ``grok_subscription`` source models; the upstream
// Grok model id a public id maps to travels under this raw metadata key.
export const GROK_MODEL_ID_PREFIX = "grok/";
export const CURSOR_MODEL_ID_PREFIX = "cursor/";
export const GROK_UPSTREAM_MODEL_METADATA_KEY = "upstream_model";

// Default Cursor API host of the Agent v1 transport; the stored base URL
// overrides it per source.
export const CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL = "https://api2.cursor.sh";
export const GEMINI_SUBSCRIPTION_BASE_URL = "https://cloudcode-pa.googleapis.com";
export const GEMINI_MODEL_ID_PREFIX = "gemini/";

export const ModelSourceModelSchema = z.object({
  id: z.number(),
  sourceId: z.string(),
  model: z.string(),
  displayName: z.string().nullable().default(null),
  contextWindow: z.number().int().positive().nullable().default(null),
  maxOutputTokens: z.number().int().positive().nullable().default(null),
  supportsStreaming: z.boolean().default(true),
  supportsTools: z.boolean().default(false),
  supportsVision: z.boolean().default(false),
  inputPer1M: z.number().nullable().default(null),
  cachedInputPer1M: z.number().nullable().default(null),
  outputPer1M: z.number().nullable().default(null),
  audioPerMinute: z.number().nullable().default(null),
  rawMetadataJson: z.string().nullable().default(null),
  isEnabled: z.boolean().default(true),
  createdAt: z.iso.datetime({ offset: true }),
  updatedAt: z.iso.datetime({ offset: true }),
});

export const ModelSourceSchema = z.object({
  id: z.string(),
  name: z.string(),
  // Kept a plain string: the dashboard renders whatever kind the backend
  // persisted instead of failing to parse the whole list on an unknown kind.
  kind: z.string(),
  baseUrl: z.string(),
  isEnabled: z.boolean(),
  healthStatus: z.string(),
  supportsChatCompletions: z.boolean(),
  supportsResponses: z.boolean(),
  supportsAudioTranscriptions: z.boolean().default(false),
  supportsEmbeddings: z.boolean().default(false),
  supportsDecisions: z.boolean().default(false),
  supportsSystemone: z.boolean().default(false),
  timeoutSeconds: z.number().int().positive().nullable().default(null),
  maxConcurrency: z.number().int().positive().nullable().default(null),
  createdAt: z.iso.datetime({ offset: true }),
  updatedAt: z.iso.datetime({ offset: true }),
  models: z.array(ModelSourceModelSchema).default([]),
});

export const ModelSourcesResponseSchema = z.object({
  sources: z.array(ModelSourceSchema).default([]),
});

export const ModelSourceModelInputSchema = z.object({
  model: z.string().min(1).max(255),
  displayName: z.string().max(255).nullable().optional(),
  contextWindow: z.number().int().positive().nullable().optional(),
  maxOutputTokens: z.number().int().positive().nullable().optional(),
  supportsStreaming: z.boolean().optional(),
  supportsTools: z.boolean().optional(),
  supportsVision: z.boolean().optional(),
  inputPer1M: z.number().nonnegative().nullable().optional(),
  cachedInputPer1M: z.number().nonnegative().nullable().optional(),
  outputPer1M: z.number().nonnegative().nullable().optional(),
  audioPerMinute: z.number().nonnegative().nullable().optional(),
  rawMetadataJson: z.string().nullable().optional(),
  isEnabled: z.boolean().optional(),
});

export const ModelSourceCreateRequestSchema = z.object({
  // Defaults to the existing OpenAI-compatible endpoint source, matching the
  // backend create contract; subscription kinds use their declared contracts.
  kind: ModelSourceKindSchema.default(MODEL_SOURCE_KIND_OPENAI_COMPATIBLE),
  name: z.string().min(1).max(128),
  baseUrl: z.string().min(1).max(2048),
  apiKey: z.string().min(1).nullable().optional(),
  supportsChatCompletions: z.boolean().optional(),
  supportsResponses: z.boolean().optional(),
  supportsAudioTranscriptions: z.boolean().optional(),
  supportsEmbeddings: z.boolean().optional(),
  supportsDecisions: z.boolean().optional(),
  supportsSystemone: z.boolean().optional(),
  timeoutSeconds: z.number().int().positive().nullable().optional(),
  maxConcurrency: z.number().int().positive().nullable().optional(),
  models: z.array(ModelSourceModelInputSchema).default([]),
});

export const ModelSourceUpdateRequestSchema = z.object({
  // ``kind`` is immutable server-side (same value is accepted, anything else
  // rejected); the dashboard never sends it on update.
  kind: ModelSourceKindSchema.optional(),
  name: z.string().min(1).max(128).optional(),
  baseUrl: z.string().min(1).max(2048).optional(),
  apiKey: z.string().min(1).nullable().optional(),
  isEnabled: z.boolean().optional(),
  supportsChatCompletions: z.boolean().optional(),
  supportsResponses: z.boolean().optional(),
  supportsAudioTranscriptions: z.boolean().optional(),
  supportsEmbeddings: z.boolean().optional(),
  supportsDecisions: z.boolean().optional(),
  supportsSystemone: z.boolean().optional(),
  timeoutSeconds: z.number().int().positive().nullable().optional(),
  maxConcurrency: z.number().int().positive().nullable().optional(),
  models: z.array(ModelSourceModelInputSchema).optional(),
});

export type ModelSource = z.infer<typeof ModelSourceSchema>;
export type ModelSourceModel = z.infer<typeof ModelSourceModelSchema>;
export type ModelSourceModelInput = z.infer<typeof ModelSourceModelInputSchema>;
export type ModelSourceCreateRequest = z.infer<typeof ModelSourceCreateRequestSchema>;
export type ModelSourceUpdateRequest = z.infer<typeof ModelSourceUpdateRequestSchema>;
