import { useReducer } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm, useWatch } from "react-hook-form";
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
  cursorModelInputsFromForm,
  geminiModelInputsFromForm,
  grokModelInputsFromForm,
  initialCursorModelSourceDraft,
  initialGeminiModelSourceDraft,
  initialGrokModelSourceDraft,
  initialModelSourceDraft,
  modelInputsFromForm,
  modelSourceDraftReducer,
  type ModelSourceFormValues,
} from "@/features/model-sources/components/model-source-form";
import {
  CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
  GEMINI_SUBSCRIPTION_BASE_URL,
  GROK_SUBSCRIPTION_BASE_URL,
  MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
  type ModelSourceCreateRequest,
  type ModelSourceKind,
} from "@/features/model-sources/schemas";

export type ModelSourceCreateDialogProps = {
  open: boolean;
  busy: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (payload: ModelSourceCreateRequest) => Promise<void>;
};

export function ModelSourceCreateDialog({
  open,
  busy,
  onOpenChange,
  onSubmit,
}: ModelSourceCreateDialogProps) {
  const { t } = useTranslation();
  const form = useForm<ModelSourceFormValues>({
    // The resolver rebuilds per kind so the Grok contract (fixed endpoint, no
    // API key, mapping-line models) validates without remounting the form.
    resolver: (values, context, options) =>
      zodResolver(createModelSourceFormSchema(t, values.kind))(values, context, options),
    defaultValues: {
      kind: "openai_compatible",
      name: "",
      baseUrl: "",
      apiKey: "",
      models: "",
    },
  });
  const kind = useWatch({ control: form.control, name: "kind" });
  const isGrok = kind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION;
  const isCursor = kind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION;
  const isGemini = kind === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION;
  const [draft, updateDraft] = useReducer(modelSourceDraftReducer, initialModelSourceDraft);

  const handleKindChange = (nextKind: ModelSourceKind) => {
    form.setValue("kind", nextKind);
    // The kinds list models in different formats, a Grok source owns a single
    // fixed endpoint and a Cursor source defaults to the pinned Cursor host,
    // so switching resets both instead of carrying half-interpretable text
    // over.
    form.setValue(
      "baseUrl",
      nextKind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
        ? GROK_SUBSCRIPTION_BASE_URL
        : nextKind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
          ? CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL
          : nextKind === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
            ? GEMINI_SUBSCRIPTION_BASE_URL
            : "",
    );
    form.setValue("models", "");
    updateDraft(
      nextKind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
        ? initialGrokModelSourceDraft
        : nextKind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
          ? initialCursorModelSourceDraft
          : nextKind === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
            ? initialGeminiModelSourceDraft
            : initialModelSourceDraft,
    );
  };

  const handleSubmit = async (values: ModelSourceFormValues) => {
    const kind = values.kind;
    const isGrok = kind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION;
    const isCursor = kind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION;
    const isGemini = kind === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION;
    const payload: ModelSourceCreateRequest = {
      kind,
      name: values.name,
      baseUrl: values.baseUrl,
      supportsChatCompletions: draft.supportsChatCompletions,
      supportsResponses: draft.supportsResponses,
      supportsAudioTranscriptions: draft.supportsAudioTranscriptions,
      supportsEmbeddings: draft.supportsEmbeddings,
      supportsDecisions: draft.supportsDecisions,
      supportsSystemone: draft.supportsSystemone,
      models: isGrok
        ? grokModelInputsFromForm(values, draft)
        : isCursor
          ? cursorModelInputsFromForm(values, draft)
          : isGemini
            ? geminiModelInputsFromForm(values, draft)
            : modelInputsFromForm(values, draft),
    };
    // Subscription sources store no source API key: sending the field at all
    // would fail the backend contract. An empty OpenAI-compatible key keeps
    // meaning "no key".
    if (!isGrok && !isCursor && !isGemini) {
      payload.apiKey = values.apiKey.trim() ? values.apiKey.trim() : undefined;
    }
    await onSubmit(payload);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-clip p-0 sm:max-w-2xl">
        <DialogHeader className="shrink-0 px-6 pt-6 pr-12 pb-2">
          <DialogTitle>{t("modelSources.createDialog.title")}</DialogTitle>
          <DialogDescription>{t("modelSources.createDialog.description")}</DialogDescription>
        </DialogHeader>

        <Form {...form}>
          <form onSubmit={form.handleSubmit(handleSubmit)} className="flex min-h-0 flex-1 flex-col">
            <div
              className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-6 pb-4"
              data-testid="model-source-create-scroll-region"
            >
              <ModelSourceFormFields
                control={form.control}
                draft={draft}
                updateDraft={updateDraft}
                kind={kind}
                kindLabel={t(
                  isGrok
                    ? "modelSources.kinds.grokSubscription"
                    : isCursor
                      ? "modelSources.kinds.cursorSubscription"
                      : isGemini
                        ? "modelSources.kinds.geminiSubscription"
                        : "modelSources.kinds.openaiCompatible",
                )}
                kindEditable
                onKindChange={handleKindChange}
                apiKeyLabel={t("modelSources.fields.upstreamApiKey")}
              />
            </div>
            <DialogFooter className="shrink-0 border-t px-6 py-4">
              <Button type="submit" disabled={busy || form.formState.isSubmitting}>
                {t("common.actions.create")}
              </Button>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  );
}
