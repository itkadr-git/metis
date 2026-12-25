import { z } from "zod";
import type { TFunction } from "i18next";

import {
  CURSOR_MODEL_ID_PREFIX,
  CURSOR_SUBSCRIPTION_BASE_URL,
  GROK_SUBSCRIPTION_BASE_URL,
  GROK_UPSTREAM_MODEL_METADATA_KEY,
  MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
  MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
  ModelSourceKindSchema,
  type ModelSourceKind,
} from "@/features/model-sources/schemas";
import type {
  ModelSource,
  ModelSourceModelInput,
} from "@/features/model-sources/schemas";

// The form schema is kind-aware: a ``grok_subscription`` source has a fixed,
// operator-uneditable base URL, no source API key, and lists models as
// ``grok/<public-id>=<upstream-model-id>`` mapping lines instead of plain ids.
export function createModelSourceFormSchema(
  t: TFunction,
  kind: ModelSourceKind = MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
) {
  const isMapping = kind !== MODEL_SOURCE_KIND_OPENAI_COMPATIBLE;
  const fixedBaseUrl = kind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION ? GROK_SUBSCRIPTION_BASE_URL : CURSOR_SUBSCRIPTION_BASE_URL;
  return z.object({
    kind: ModelSourceKindSchema,
    name: z.string().min(1, t("modelSources.validation.nameRequired")),
    baseUrl: isMapping
      ? z.string().refine(
          (value) => value === fixedBaseUrl,
          t("modelSources.validation.grokBaseUrlFixed"),
        )
      : z.string().min(1, t("modelSources.validation.baseUrlRequired")),
    apiKey: z.string(),
    models: isMapping
      ? z
          .string()
          .min(1, t("modelSources.validation.modelsRequired"))
          .refine((value) => isValidGrokModelMappings(value, kind), t("modelSources.validation.grokMappingInvalid"))
          .refine((value) => hasNoDuplicateGrokPublicIds(value, kind), t("modelSources.validation.grokDuplicate"))
      : z.string().min(1, t("modelSources.validation.modelsRequired")),
  });
}

export type ModelSourceFormValues = z.infer<ReturnType<typeof createModelSourceFormSchema>>;

// Per-model settings the dialogs apply uniformly across every model ID entered
// for the source. Pricing is USD per 1M tokens; blank means "unknown" (cost
// settles at $0 for that model).
export type ModelSourceDraft = {
  supportsChatCompletions: boolean;
  supportsResponses: boolean;
  supportsAudioTranscriptions: boolean;
  supportsEmbeddings: boolean;
  supportsDecisions: boolean;
  supportsSystemone: boolean;
  supportsStreaming: boolean;
  supportsTools: boolean;
  supportsVision: boolean;
  supportsReasoning: boolean;
  reasoningEffortsInput: string;
  reasoningEfforts: string[];
  defaultReasoningEffort: string;
  contextWindow: string;
  maxOutputTokens: string;
  inputPer1M: string;
  cachedInputPer1M: string;
  outputPer1M: string;
  audioPerMinute: string;
};

export const initialModelSourceDraft: ModelSourceDraft = {
  supportsChatCompletions: true,
  supportsResponses: false,
  supportsAudioTranscriptions: false,
  supportsEmbeddings: false,
  supportsDecisions: false,
  supportsSystemone: false,
  supportsStreaming: true,
  supportsTools: false,
  supportsVision: false,
  supportsReasoning: false,
  reasoningEffortsInput: "",
  reasoningEfforts: [],
  defaultReasoningEffort: "",
  contextWindow: "",
  maxOutputTokens: "",
  inputPer1M: "",
  cachedInputPer1M: "",
  outputPer1M: "",
  audioPerMinute: "",
};

// The fixed kind contract of ``grok_subscription``: Responses streaming only,
// no other route shape. The dashboard locks these toggles in both dialogs.
export const initialGrokModelSourceDraft: ModelSourceDraft = {
  ...initialModelSourceDraft,
  supportsChatCompletions: false,
  supportsResponses: true,
  supportsStreaming: true,
};

export function modelSourceDraftReducer(
  state: ModelSourceDraft,
  patch: Partial<ModelSourceDraft>,
): ModelSourceDraft {
  return { ...state, ...patch };
}

function parsePositiveInt(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
}

function parseNonNegativeFloat(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number.parseFloat(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : undefined;
}

// The backend has no first-class reasoning column; the flag lives in the
// model's raw metadata JSON, which the proxy reads to pass reasoning fields
// through and to advertise supports_reasoning in /v1/models. Merge it into
// any raw metadata the model already carries so other keys survive edits.
const DEFAULT_REASONING_EFFORTS = ["low", "medium", "high"];

function normalizeReasoningEffort(value: string): string {
  return value.trim();
}

function dedupeReasoningEfforts(values: Iterable<string>): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const value of values) {
    const normalized = normalizeReasoningEffort(value);
    if (!normalized || seen.has(normalized)) continue;
    seen.add(normalized);
    result.push(normalized);
  }
  return result;
}

export function parseReasoningEffortsInput(value: string): string[] {
  return dedupeReasoningEfforts(value.split(/[\n,]/));
}

function normalizeDefaultReasoningEffort(
  reasoningEfforts: string[],
  defaultReasoningEffort: string,
): string {
  const normalizedDefault = normalizeReasoningEffort(defaultReasoningEffort);
  if (normalizedDefault && reasoningEfforts.includes(normalizedDefault)) {
    return normalizedDefault;
  }
  return reasoningEfforts[0] ?? "";
}

export function mergeReasoningMetadata(
  existing: string | null | undefined,
  supportsReasoning: boolean,
  reasoningEfforts: string[] = [],
  defaultReasoningEffort = "",
): string | null {
  let metadata: Record<string, unknown> = {};
  if (existing) {
    try {
      const parsed: unknown = JSON.parse(existing);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        metadata = parsed as Record<string, unknown>;
      }
    } catch {
      metadata = {};
    }
  }
  if (supportsReasoning) {
    metadata.supports_reasoning = true;
    if (reasoningEfforts.length > 0) {
      metadata.supported_reasoning_levels = reasoningEfforts;
      metadata.default_reasoning_level = normalizeDefaultReasoningEffort(
        reasoningEfforts,
        defaultReasoningEffort,
      );
    } else {
      delete metadata.supported_reasoning_levels;
      delete metadata.default_reasoning_level;
    }
  } else {
    delete metadata.supports_reasoning;
    delete metadata.supported_reasoning_levels;
    delete metadata.default_reasoning_level;
  }
  return Object.keys(metadata).length > 0 ? JSON.stringify(metadata) : null;
}

// ── grok_subscription model mappings ──────────────────────────────────────
// Model rows of this kind store a client-visible public id ``grok/<slug>``
// and keep the upstream Grok model id under ``upstream_model`` in the row's
// raw metadata. The dashboard edits that pair as one per-line mapping string,
// so the upstream id never leaks into the public id.

// Same shape the backend enforces on create/update: alphanumeric slug, no
// leading/trailing separator, no second slash.
const GROK_PUBLIC_ID_PATTERN = /^grok\/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$/;
const CURSOR_PUBLIC_ID_PATTERN = /^cursor\/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$/;

export type GrokModelMapping = {
  publicId: string;
  upstreamModel: string;
};

// Lines split on newlines only: the OpenAI-compatible list also treats commas
// as separators, and neither side of a mapping may contain one by accident.
function mappingMatches(publicId: string, kind: ModelSourceKind): boolean {
  return kind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
    ? publicId.startsWith(CURSOR_MODEL_ID_PREFIX) && CURSOR_PUBLIC_ID_PATTERN.test(publicId)
    : GROK_PUBLIC_ID_PATTERN.test(publicId);
}

export function parseGrokModelMappings(
  value: string,
  kind: ModelSourceKind = MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
): GrokModelMapping[] {
  const mappings: GrokModelMapping[] = [];
  for (const line of value.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const separatorIndex = trimmed.indexOf("=");
    if (separatorIndex <= 0) continue;
    const publicId = trimmed.slice(0, separatorIndex).trim();
    const upstreamModel = trimmed.slice(separatorIndex + 1).trim();
    if (!mappingMatches(publicId, kind) || !upstreamModel) continue;
    mappings.push({ publicId, upstreamModel });
  }
  return mappings;
}

export function isValidGrokModelMappings(
  value: string,
  kind: ModelSourceKind = MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
): boolean {
  const lines = value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  return lines.length > 0 && parseGrokModelMappings(value, kind).length === lines.length;
}

export function hasNoDuplicateGrokPublicIds(
  value: string,
  kind: ModelSourceKind = MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
): boolean {
  const publicIds = parseGrokModelMappings(value, kind).map((mapping) => mapping.publicId);
  return new Set(publicIds).size === publicIds.length;
}

export function grokUpstreamModelFromMetadata(
  rawMetadataJson: string | null | undefined,
): string | null {
  if (!rawMetadataJson) return null;
  try {
    const parsed: unknown = JSON.parse(rawMetadataJson);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const upstream = (parsed as Record<string, unknown>)[GROK_UPSTREAM_MODEL_METADATA_KEY];
    return typeof upstream === "string" && upstream.trim() ? upstream : null;
  } catch {
    return null;
  }
}

// Merge ``upstream_model`` into a row's raw metadata, preserving every other
// key (reasoning flags and future metadata survive mapping edits).
export function mergeGrokUpstreamMetadata(
  rawMetadataJson: string | null | undefined,
  upstreamModel: string,
): string {
  let metadata: Record<string, unknown> = {};
  if (rawMetadataJson) {
    try {
      const parsed: unknown = JSON.parse(rawMetadataJson);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        metadata = parsed as Record<string, unknown>;
      }
    } catch {
      metadata = {};
    }
  }
  metadata[GROK_UPSTREAM_MODEL_METADATA_KEY] = upstreamModel;
  return JSON.stringify(metadata);
}

// Overlay the mapping's upstream ids (and the fixed streaming flag) onto
// model inputs already built from the edited textarea. Inputs are matched by
// public id, so re-pointing an existing id at a different upstream model
// updates the metadata instead of silently keeping the stale mapping.
export function withGrokUpstreamMetadata(
  inputs: ModelSourceModelInput[],
  mappings: GrokModelMapping[],
): ModelSourceModelInput[] {
  const upstreamByPublicId = new Map(mappings.map((m) => [m.publicId, m.upstreamModel]));
  return inputs.map((input) => {
    const upstreamModel = upstreamByPublicId.get(input.model);
    if (!upstreamModel) return input;
    return {
      ...input,
      supportsStreaming: true,
      rawMetadataJson: mergeGrokUpstreamMetadata(input.rawMetadataJson, upstreamModel),
    };
  });
}

export function modelInputsFromForm(
  values: Pick<ModelSourceFormValues, "models">,
  draft: ModelSourceDraft,
  existingRawMetadata: Record<string, string | null> = {},
  existingEnabledByModel: Record<string, boolean> = {},
): ModelSourceModelInput[] {
  const contextWindow = parsePositiveInt(draft.contextWindow);
  const maxOutputTokens = parsePositiveInt(draft.maxOutputTokens);
  const inputPer1M = parseNonNegativeFloat(draft.inputPer1M);
  const cachedInputPer1M = parseNonNegativeFloat(draft.cachedInputPer1M);
  const outputPer1M = parseNonNegativeFloat(draft.outputPer1M);
  const audioPerMinute = parseNonNegativeFloat(draft.audioPerMinute);
  return values.models
    .split(/[\n,]/)
    .map((model) => model.trim())
    .filter(Boolean)
    .map((model) => ({
      model,
      displayName: model,
      contextWindow,
      maxOutputTokens,
      supportsStreaming: draft.supportsStreaming,
      supportsTools: draft.supportsTools,
      supportsVision: draft.supportsVision,
      inputPer1M: inputPer1M ?? null,
      cachedInputPer1M: cachedInputPer1M ?? null,
      outputPer1M: outputPer1M ?? null,
      audioPerMinute: audioPerMinute ?? null,
      rawMetadataJson: mergeReasoningMetadata(
        existingRawMetadata[model],
        draft.supportsReasoning,
        draft.reasoningEfforts,
        draft.defaultReasoningEffort,
      ),
      isEnabled: existingEnabledByModel[model] ?? true,
    }));
}

// grok_subscription create path: public ids come from the mapping lines and
// each row's raw metadata carries the mandatory ``upstream_model`` key.
export function grokModelInputsFromForm(
  values: Pick<ModelSourceFormValues, "models">,
  draft: ModelSourceDraft,
  existingRawMetadata: Record<string, string | null> = {},
  existingEnabledByModel: Record<string, boolean> = {},
  kind: ModelSourceKind = MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
): ModelSourceModelInput[] {
  const contextWindow = parsePositiveInt(draft.contextWindow);
  const maxOutputTokens = parsePositiveInt(draft.maxOutputTokens);
  const inputPer1M = parseNonNegativeFloat(draft.inputPer1M);
  const cachedInputPer1M = parseNonNegativeFloat(draft.cachedInputPer1M);
  const outputPer1M = parseNonNegativeFloat(draft.outputPer1M);
  const audioPerMinute = parseNonNegativeFloat(draft.audioPerMinute);
  return parseGrokModelMappings(values.models, kind).map(({ publicId, upstreamModel }) => ({
    model: publicId,
    displayName: publicId,
    contextWindow,
    maxOutputTokens,
    // The kind is Responses streaming only, so every row streams.
    supportsStreaming: true,
    supportsTools: draft.supportsTools,
    supportsVision: draft.supportsVision,
    inputPer1M: inputPer1M ?? null,
    cachedInputPer1M: cachedInputPer1M ?? null,
    outputPer1M: outputPer1M ?? null,
    audioPerMinute: audioPerMinute ?? null,
    rawMetadataJson: mergeGrokUpstreamMetadata(
      mergeReasoningMetadata(
        existingRawMetadata[publicId],
        draft.supportsReasoning,
        draft.reasoningEfforts,
        draft.defaultReasoningEffort,
      ),
      upstreamModel,
    ),
    isEnabled: existingEnabledByModel[publicId] ?? true,
  }));
}

function numberToInput(value: number | null | undefined): string {
  return value === null || value === undefined ? "" : String(value);
}

// Derive the shared draft from an existing source. The create UI applies one
// set of per-model settings to every model, so editing mirrors that by reading
// the first model's values as the representative settings.
function parseReasoningMetadata(rawMetadataJson: string | null | undefined): {
  supportsReasoning: boolean;
  reasoningEffortsInput: string;
  reasoningEfforts: string[];
  defaultReasoningEffort: string;
} {
  const fallback = {
    supportsReasoning: false,
    reasoningEffortsInput: "",
    reasoningEfforts: [],
    defaultReasoningEffort: "",
  };
  if (!rawMetadataJson) return fallback;
  try {
    const parsed: unknown = JSON.parse(rawMetadataJson);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return fallback;
    }
    const metadata = parsed as Record<string, unknown>;
    const supportsReasoning = metadata.supports_reasoning === true;
    const declaredLevels = Array.isArray(metadata.supported_reasoning_levels)
      ? dedupeReasoningEfforts(
          metadata.supported_reasoning_levels.flatMap((value): string[] => {
            if (typeof value === "string") return [value];
            if (typeof value !== "object" || value === null || Array.isArray(value)) return [];
            const effort = (value as Record<string, unknown>).effort;
            return typeof effort === "string" ? [effort] : [];
          }),
        )
      : [];
    const reasoningEfforts =
      supportsReasoning && declaredLevels.length === 0 ? DEFAULT_REASONING_EFFORTS : declaredLevels;

    return {
      supportsReasoning,
      reasoningEffortsInput: reasoningEfforts.join(", "),
      reasoningEfforts,
      defaultReasoningEffort: normalizeDefaultReasoningEffort(
        reasoningEfforts,
        typeof metadata.default_reasoning_level === "string"
          ? metadata.default_reasoning_level
          : "",
      ),
    };
  } catch {
    return fallback;
  }
}

export function draftFromSource(source: ModelSource): ModelSourceDraft {
  const firstModel = source.models[0];
  const reasoningMetadata = parseReasoningMetadata(firstModel?.rawMetadataJson);
  const draft: ModelSourceDraft = {
    supportsChatCompletions: source.supportsChatCompletions,
    supportsResponses: source.supportsResponses,
    supportsAudioTranscriptions: source.supportsAudioTranscriptions,
    supportsEmbeddings: source.supportsEmbeddings,
    supportsDecisions: source.supportsDecisions,
    supportsSystemone: source.supportsSystemone,
    supportsStreaming: firstModel?.supportsStreaming ?? true,
    supportsTools: firstModel?.supportsTools ?? false,
    supportsVision: firstModel?.supportsVision ?? false,
    supportsReasoning: reasoningMetadata.supportsReasoning,
    reasoningEffortsInput: reasoningMetadata.reasoningEffortsInput,
    reasoningEfforts: reasoningMetadata.reasoningEfforts,
    defaultReasoningEffort: reasoningMetadata.defaultReasoningEffort,
    contextWindow: numberToInput(firstModel?.contextWindow),
    maxOutputTokens: numberToInput(firstModel?.maxOutputTokens),
    inputPer1M: numberToInput(firstModel?.inputPer1M),
    cachedInputPer1M: numberToInput(firstModel?.cachedInputPer1M),
    outputPer1M: numberToInput(firstModel?.outputPer1M),
    audioPerMinute: numberToInput(firstModel?.audioPerMinute),
  };
  // The kind contract is fixed server-side; clamp the draft so a stored row
  // can never surface editable, contradictory route capabilities in the UI.
  if (source.kind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION) {
    return {
      ...draft,
      supportsChatCompletions: initialGrokModelSourceDraft.supportsChatCompletions,
      supportsResponses: initialGrokModelSourceDraft.supportsResponses,
      supportsAudioTranscriptions: initialGrokModelSourceDraft.supportsAudioTranscriptions,
      supportsEmbeddings: initialGrokModelSourceDraft.supportsEmbeddings,
      supportsDecisions: initialGrokModelSourceDraft.supportsDecisions,
      supportsSystemone: initialGrokModelSourceDraft.supportsSystemone,
      supportsStreaming: initialGrokModelSourceDraft.supportsStreaming,
    };
  }
  return draft;
}

export function modelIdsToInput(source: ModelSource): string {
  return source.models.map((model) => model.model).join(", ");
}

// Edit-dialog prefill for grok_subscription sources: one editable mapping
// line per stored row, ``grok/<public-id>=<upstream-model-id>``.
export function formatGrokModelMappings(source: ModelSource): string {
  return source.models
    .map((model) => `${model.model}=${grokUpstreamModelFromMetadata(model.rawMetadataJson) ?? ""}`)
    .join("\n");
}

export function rawMetadataByModel(source: ModelSource): Record<string, string | null> {
  return Object.fromEntries(source.models.map((model) => [model.model, model.rawMetadataJson]));
}

export function enabledByModel(source: ModelSource): Record<string, boolean> {
  return Object.fromEntries(source.models.map((model) => [model.model, model.isEnabled]));
}
