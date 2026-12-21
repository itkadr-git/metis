import { useReducer } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Form } from "@/components/ui/form";
import { ModelSourceFormFields } from "@/features/model-sources/components/model-source-form-fields";
import {
  createModelSourceFormSchema,
  draftFromSource,
  formatCursorModelMappings,
  formatGeminiModelMappings,
  formatGrokModelMappings,
  grokUpstreamModelFromMetadata,
  mergeReasoningMetadata,
  modelIdsToInput,
  modelSourceDraftReducer,
  parseCursorModelMappings,
  parseGeminiModelMappings,
  parseGrokModelMappings,
  rawMetadataByModel,
  withGrokUpstreamMetadata,
  type ModelSourceDraft,
  type ModelSourceFormValues,
} from "@/features/model-sources/components/model-source-form";
import {
  isModelSourceKind,
  type ModelSource,
  type ModelSourceModel,
  type ModelSourceUpdateRequest,
  type ModelSourceModelInput,
  type ModelSourceKind,
} from "@/features/model-sources/schemas";

type ModelDraftChangeFlags = {
  contextWindow: boolean;
  maxOutputTokens: boolean;
  inputPer1M: boolean;
  cachedInputPer1M: boolean;
  outputPer1M: boolean;
  audioPerMinute: boolean;
  supportsStreaming: boolean;
  supportsTools: boolean;
  supportsVision: boolean;
  supportsReasoning: boolean;
};

function parsePositiveInt(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function parseNonNegativeFloat(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number.parseFloat(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function splitModelIds(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((model) => model.trim())
    .filter(Boolean);
}

function modelIdsMatch(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  return left.every((model, index) => model === right[index]);
}

function getModelDraftChangeFlags(
  draft: ModelSourceDraft,
  initialDraft: ModelSourceDraft,
): ModelDraftChangeFlags {
  return {
    contextWindow: draft.contextWindow !== initialDraft.contextWindow,
    maxOutputTokens: draft.maxOutputTokens !== initialDraft.maxOutputTokens,
    inputPer1M: draft.inputPer1M !== initialDraft.inputPer1M,
    cachedInputPer1M: draft.cachedInputPer1M !== initialDraft.cachedInputPer1M,
    outputPer1M: draft.outputPer1M !== initialDraft.outputPer1M,
    audioPerMinute: draft.audioPerMinute !== initialDraft.audioPerMinute,
    supportsStreaming: draft.supportsStreaming !== initialDraft.supportsStreaming,
    supportsTools: draft.supportsTools !== initialDraft.supportsTools,
    supportsVision: draft.supportsVision !== initialDraft.supportsVision,
    supportsReasoning:
      draft.supportsReasoning !== initialDraft.supportsReasoning ||
      JSON.stringify(draft.reasoningEfforts) !== JSON.stringify(initialDraft.reasoningEfforts) ||
      draft.defaultReasoningEffort !== initialDraft.defaultReasoningEffort,
  };
}

function hasAnyModelDraftChange(flags: ModelDraftChangeFlags): boolean {
  return Object.values(flags).some(Boolean);
}

function buildModelInputs(
  modelNames: string[],
  draft: ModelSourceDraft,
  draftChangeFlags: ModelDraftChangeFlags,
  existingModelsByName: Map<string, ModelSourceModel>,
): ModelSourceModelInput[] {
  return modelNames.map((model) => {
    const existingModel = existingModelsByName.get(model);

    return {
      model,
      displayName: existingModel?.displayName ?? model,
      contextWindow: draftChangeFlags.contextWindow
        ? parsePositiveInt(draft.contextWindow)
        : existingModel?.contextWindow ?? null,
      maxOutputTokens: draftChangeFlags.maxOutputTokens
        ? parsePositiveInt(draft.maxOutputTokens)
        : existingModel?.maxOutputTokens ?? null,
      supportsStreaming: draftChangeFlags.supportsStreaming
        ? draft.supportsStreaming
        : existingModel?.supportsStreaming ?? true,
      supportsTools: draftChangeFlags.supportsTools
        ? draft.supportsTools
        : existingModel?.supportsTools ?? false,
      supportsVision: draftChangeFlags.supportsVision
        ? draft.supportsVision
        : existingModel?.supportsVision ?? false,
      inputPer1M: draftChangeFlags.inputPer1M
        ? parseNonNegativeFloat(draft.inputPer1M)
        : existingModel?.inputPer1M ?? null,
      cachedInputPer1M: draftChangeFlags.cachedInputPer1M
        ? parseNonNegativeFloat(draft.cachedInputPer1M)
        : existingModel?.cachedInputPer1M ?? null,
      outputPer1M: draftChangeFlags.outputPer1M
        ? parseNonNegativeFloat(draft.outputPer1M)
        : existingModel?.outputPer1M ?? null,
      audioPerMinute: draftChangeFlags.audioPerMinute
        ? parseNonNegativeFloat(draft.audioPerMinute)
        : existingModel?.audioPerMinute ?? null,
      rawMetadataJson: draftChangeFlags.supportsReasoning
        ? mergeReasoningMetadata(
            existingModel?.rawMetadataJson,
            draft.supportsReasoning,
            draft.reasoningEfforts,
            draft.defaultReasoningEffort,
          )
        : existingModel?.rawMetadataJson ?? null,
      isEnabled: existingModel?.isEnabled ?? true,
    };
  });
}

export type ModelSourceEditDialogProps = {
  open: boolean;
  busy: boolean;
  source: ModelSource | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (sourceId: string, payload: ModelSourceUpdateRequest) => Promise<void>;
};

type ModelSourceEditFormProps = {
  source: ModelSource;
  busy: boolean;
  onSubmit: (sourceId: string, payload: ModelSourceUpdateRequest) => Promise<void>;
  onClose: () => void;
};

function ModelSourceEditForm({ source, busy, onSubmit, onClose }: ModelSourceEditFormProps) {
  const { t } = useTranslation();
  // The kind is immutable server-side; the edit dialog renders it read-only
  // and derives its field contract from the stored value.
  const kind: ModelSourceKind = isModelSourceKind(source.kind) ? source.kind : "openai_compatible";
  const isGrok = kind === "grok_subscription";
  const isCursor = kind === "cursor_subscription";
  const isGemini = kind === "gemini_subscription";
  const isSubscription = isGrok || isCursor || isGemini;
  const form = useForm<ModelSourceFormValues>({
    resolver: (values, context, options) =>
      zodResolver(createModelSourceFormSchema(t, kind))(values, context, options),
    defaultValues: {
      kind,
      name: source.name,
      baseUrl: source.baseUrl,
      apiKey: "",
      models: isGrok
        ? formatGrokModelMappings(source)
        : isCursor
          ? formatCursorModelMappings(source)
          : isGemini
            ? formatGeminiModelMappings(source)
            : modelIdsToInput(source),
    },
  });
  const [draft, updateDraft] = useReducer(modelSourceDraftReducer, source, draftFromSource);

  const handleSubmit = async (values: ModelSourceFormValues) => {
    const initialDraft = draftFromSource(source);
    const draftChangeFlags = getModelDraftChangeFlags(draft, initialDraft);
    const sourceModelIds = source.models.map((model) => model.model);
    const mappings = isGrok
      ? parseGrokModelMappings(values.models)
      : isCursor
        ? parseCursorModelMappings(values.models)
        : isGemini
          ? parseGeminiModelMappings(values.models)
          : [];
    const modelNames = isSubscription ? mappings.map((mapping) => mapping.publicId) : splitModelIds(values.models);
    const existingMetadata = rawMetadataByModel(source);
    // A mapping edit that only re-points an existing public id at another
    // upstream model must still send the model rows, or the new mapping
    // would be silently dropped.
    const upstreamChanged =
      isSubscription &&
      mappings.some(
        ({ publicId, upstreamModel }) =>
          grokUpstreamModelFromMetadata(existingMetadata[publicId]) !== upstreamModel,
      );
    const modelIdsChanged = upstreamChanged || !modelIdsMatch(modelNames, sourceModelIds);

    const payload: ModelSourceUpdateRequest = {
      name: values.name,
      baseUrl: values.baseUrl,
      supportsChatCompletions: draft.supportsChatCompletions,
      supportsResponses: draft.supportsResponses,
      supportsAudioTranscriptions: draft.supportsAudioTranscriptions,
      supportsEmbeddings: draft.supportsEmbeddings,
      supportsDecisions: draft.supportsDecisions,
      supportsSystemone: draft.supportsSystemone,
    };

    if (modelIdsChanged || hasAnyModelDraftChange(draftChangeFlags)) {
      const existingModelsByName = new Map(source.models.map((model) => [model.model, model]));
      const inputs = buildModelInputs(modelNames, draft, draftChangeFlags, existingModelsByName);
      // The Grok kind always streams; the Cursor kind keeps the operator's
      // streaming toggle on the rebuilt rows.
      payload.models = isSubscription
        ? withGrokUpstreamMetadata(inputs, mappings, isGrok ? true : draft.supportsStreaming)
        : inputs;
    }

    // The stored key is never returned, so a blank field means "keep it";
    // only a typed value updates the credential. grok_subscription sources
    // store no source API key at all, so the field is omitted for them even
    // when some value slipped in.
    const apiKey = values.apiKey.trim();
    if (!isSubscription && apiKey) {
      payload.apiKey = apiKey;
    }
    try {
      await onSubmit(source.id, payload);
    } catch {
      return;
    }
    onClose();
  };

  return (
    <Form {...form}>
      <form onSubmit={form.handleSubmit(handleSubmit)} className="flex min-h-0 flex-1 flex-col">
        <div
          className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-6 pb-4"
          data-testid="model-source-edit-scroll-region"
        >
          <ModelSourceFormFields
            control={form.control}
            draft={draft}
            updateDraft={updateDraft}
            kind={kind}
            kindLabel={
              isModelSourceKind(source.kind)
                ? t(
                    isGrok
                      ? "modelSources.kinds.grokSubscription"
                      : isCursor
                        ? "modelSources.kinds.cursorSubscription"
                        : isGemini
                          ? "modelSources.kinds.geminiSubscription"
                          : "modelSources.kinds.openaiCompatible",
                  )
                : source.kind
            }
            kindEditable={false}
            apiKeyLabel={t("modelSources.fields.upstreamApiKey")}
            apiKeyPlaceholder={isSubscription ? undefined : t("modelSources.editDialog.keepCurrentKey")}
          />
        </div>
        <DialogFooter className="shrink-0 border-t px-6 py-4">
          <Button type="submit" disabled={busy || form.formState.isSubmitting}>
            {t("common.actions.save")}
          </Button>
        </DialogFooter>
      </form>
    </Form>
  );
}

export function ModelSourceEditDialog({
  open,
  busy,
  source,
  onOpenChange,
  onSubmit,
}: ModelSourceEditDialogProps) {
  const { t } = useTranslation();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-clip p-0 sm:max-w-2xl">
        <DialogHeader className="shrink-0 px-6 pt-6 pr-12 pb-2">
          <DialogTitle>{t("modelSources.editDialog.title")}</DialogTitle>
          <DialogDescription>{t("modelSources.editDialog.description")}</DialogDescription>
        </DialogHeader>

        {source ? (
          <ModelSourceEditForm
            key={`${source.id}:${open ? "open" : "closed"}`}
            source={source}
            busy={busy}
            onSubmit={onSubmit}
            onClose={() => onOpenChange(false)}
          />
        ) : (
          <p className="px-6 pb-6 text-sm text-muted-foreground">{t("modelSources.editDialog.selectSource")}</p>
        )}
      </DialogContent>
    </Dialog>
  );
}
