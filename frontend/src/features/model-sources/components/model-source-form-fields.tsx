import type { Control } from "react-hook-form";
import { useTranslation } from "react-i18next";

import { Checkbox } from "@/components/ui/checkbox";
import { FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL,
  GEMINI_SUBSCRIPTION_BASE_URL,
  MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
  MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
  MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
  type ModelSourceKind,
} from "@/features/model-sources/schemas";
import type {
  ModelSourceDraft,
  ModelSourceFormValues,
} from "@/features/model-sources/components/model-source-form";
import { parseReasoningEffortsInput } from "@/features/model-sources/components/model-source-form";

type ModelSourceFormFieldsProps = {
  control: Control<ModelSourceFormValues>;
  draft: ModelSourceDraft;
  updateDraft: (patch: Partial<ModelSourceDraft>) => void;
  kind: ModelSourceKind;
  kindLabel: string;
  kindEditable: boolean;
  onKindChange?: (kind: ModelSourceKind) => void;
  apiKeyLabel: string;
  apiKeyPlaceholder?: string;
};

const CAPABILITY_TOGGLES = [
  ["supportsChatCompletions", "modelSources.capabilities.chatCompletions"] as const,
  ["supportsResponses", "modelSources.capabilities.responses"] as const,
  ["supportsAudioTranscriptions", "modelSources.capabilities.audioTranscriptions"] as const,
  ["supportsEmbeddings", "modelSources.capabilities.embeddings"] as const,
  ["supportsDecisions", "modelSources.capabilities.decisions"] as const,
  ["supportsSystemone", "modelSources.capabilities.systemone"] as const,
  ["supportsStreaming", "modelSources.capabilities.streaming"] as const,
  ["supportsTools", "modelSources.capabilities.tools"] as const,
  ["supportsVision", "modelSources.capabilities.vision"] as const,
  ["supportsReasoning", "modelSources.capabilities.reasoning"] as const,
];

// Route capabilities a grok_subscription source must always report: Responses
// streaming only. Values here are rendered disabled so the operator cannot
// submit a shape the backend fails closed on.
const GROK_LOCKED_CAPABILITIES: Partial<Record<keyof ModelSourceDraft, boolean>> = {
  supportsChatCompletions: false,
  supportsResponses: true,
  supportsAudioTranscriptions: false,
  supportsEmbeddings: false,
  supportsDecisions: false,
  supportsSystemone: false,
  supportsStreaming: true,
};

// Route capabilities a cursor_subscription source must always report:
// Responses only, but streaming stays operator-editable because the
// transport serves both streaming and synthesized non-streaming turns.
const CURSOR_LOCKED_CAPABILITIES: Partial<Record<keyof ModelSourceDraft, boolean>> = {
  supportsChatCompletions: false,
  supportsResponses: true,
  supportsAudioTranscriptions: false,
  supportsEmbeddings: false,
  supportsDecisions: false,
  supportsSystemone: false,
};
const GEMINI_LOCKED_CAPABILITIES = CURSOR_LOCKED_CAPABILITIES;

const DEFAULT_REASONING_EFFORTS = ["low", "medium", "high"];

// Same visual box as Input, as a multi-line control: subscription mappings
// are one ``<prefix><public-id>=<upstream-model-id>`` pair per line.
function SubscriptionModelsTextarea({
  value,
  onChange,
  onBlur,
  name,
  placeholder,
  disabled,
  testId,
}: {
  value: string;
  onChange: (event: React.ChangeEvent<HTMLTextAreaElement>) => void;
  onBlur: () => void;
  name: string;
  placeholder?: string;
  disabled?: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  return (
    <textarea
      name={name}
      placeholder={placeholder}
      value={value}
      onChange={onChange}
      onBlur={onBlur}
      disabled={disabled}
      rows={3}
      autoComplete="off"
      spellCheck={false}
      aria-label={t("apiKeys.table.models")}
      data-testid={testId}
      className="border-input dark:bg-input/30 placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-ring/50 aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 h-auto min-h-[5.5rem] w-full rounded-md border bg-transparent px-3 py-2 text-base shadow-xs transition-[color,box-shadow] outline-none focus-visible:ring-[3px] disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm"
    />
  );
}

export function ModelSourceFormFields({
  control,
  draft,
  updateDraft,
  kind,
  kindLabel,
  kindEditable,
  onKindChange,
  apiKeyLabel,
  apiKeyPlaceholder,
}: ModelSourceFormFieldsProps) {
  const { t } = useTranslation();
  const isGrok = kind === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION;
  const isCursor = kind === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION;
  const isGemini = kind === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION;
  const isSubscription = isGrok || isCursor || isGemini;
  return (
    <>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="model-source-kind">
            {t("modelSources.fields.sourceType")}
          </label>
          {kindEditable && onKindChange ? (
            <Select
              value={kind}
              onValueChange={(value) => {
                if (
                  value === MODEL_SOURCE_KIND_OPENAI_COMPATIBLE ||
                  value === MODEL_SOURCE_KIND_GROK_SUBSCRIPTION ||
                  value === MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION ||
                  value === MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
                ) {
                  onKindChange(value);
                }
              }}
            >
              <SelectTrigger id="model-source-kind" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={MODEL_SOURCE_KIND_OPENAI_COMPATIBLE}>
                  {t("modelSources.kinds.openaiCompatible")}
                </SelectItem>
                <SelectItem value={MODEL_SOURCE_KIND_GROK_SUBSCRIPTION}>
                  {t("modelSources.kinds.grokSubscription")}
                </SelectItem>
                <SelectItem value={MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION}>
                  {t("modelSources.kinds.cursorSubscription")}
                </SelectItem>
                <SelectItem value={MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION}>
                  {t("modelSources.kinds.geminiSubscription")}
                </SelectItem>
              </SelectContent>
            </Select>
          ) : (
            <Input
              id="model-source-kind"
              value={kindLabel}
              readOnly
              aria-readonly
              disabled
              className="text-muted-foreground"
              data-testid="model-source-kind-input"
            />
          )}
        </div>

        <FormField
          control={control}
          name="name"
          render={({ field }) => (
            <FormItem>
              <FormLabel>{t("apiKeys.table.name")}</FormLabel>
              <FormControl>
                <Input {...field} autoComplete="off" />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
      </div>

      <FormField
        control={control}
        name="baseUrl"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t("modelSources.fields.baseUrl")}</FormLabel>
            <FormControl>
              <Input
                {...field}
                placeholder={
                  isCursor
                    ? CURSOR_SUBSCRIPTION_DEFAULT_BASE_URL
                    : isGemini
                      ? GEMINI_SUBSCRIPTION_BASE_URL
                      : "https://api.example.com/v1"
                }
                autoComplete="off"
                readOnly={isGrok || isGemini}
                {...(isGrok || isGemini ? { "aria-readonly": true } : {})}
                className={isGrok || isGemini ? "text-muted-foreground" : undefined}
                data-testid={
                  isGrok
                    ? "grok-base-url-input"
                    : isCursor
                      ? "cursor-base-url-input"
                      : isGemini
                        ? "gemini-base-url-input"
                        : undefined
                }
              />
            </FormControl>
            {isGrok ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.grokBaseUrlHint")}</p>
            ) : isCursor ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.cursorBaseUrlHint")}</p>
            ) : isGemini ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.geminiBaseUrlHint")}</p>
            ) : null}
            <FormMessage />
          </FormItem>
        )}
      />

      {isSubscription ? (
        <p
          className="text-xs text-muted-foreground"
          data-testid={
            isCursor ? "cursor-no-api-key-note" : isGemini ? "gemini-no-api-key-note" : "grok-no-api-key-note"
          }
        >
          {t(
            isCursor
              ? "modelSources.fields.cursorNoApiKey"
              : isGemini
                ? "modelSources.fields.geminiNoApiKey"
                : "modelSources.fields.grokNoApiKey",
          )}
        </p>
      ) : (
        <FormField
          control={control}
          name="apiKey"
          render={({ field }) => (
            <FormItem>
              <FormLabel>{apiKeyLabel}</FormLabel>
              <FormControl>
                <Input {...field} type="password" autoComplete="new-password" placeholder={apiKeyPlaceholder} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
      )}

      <FormField
        control={control}
        name="models"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t("apiKeys.table.models")}</FormLabel>
            <FormControl>
              {isSubscription ? (
                <SubscriptionModelsTextarea
                  name={field.name}
                  value={field.value}
                  onChange={field.onChange}
                  onBlur={field.onBlur}
                  placeholder={
                    isCursor
                      ? "cursor/composer-fast-1=composer-fast-1"
                      : isGemini
                        ? "gemini/flash-latest=gemini-2.5-flash"
                        : "grok/beta-coder=grok-code-fast-1"
                  }
                  testId={
                    isCursor
                      ? "cursor-model-mappings-input"
                      : isGemini
                        ? "gemini-model-mappings-input"
                        : "grok-model-mappings-input"
                  }
                />
              ) : (
                <Input {...field} placeholder="deepseek-v4-flash, local-coder" autoComplete="off" />
              )}
            </FormControl>
            {isGrok ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.grokModelsDescription")}</p>
            ) : isCursor ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.cursorModelsDescription")}</p>
            ) : isGemini ? (
              <p className="text-xs text-muted-foreground">{t("modelSources.fields.geminiModelsDescription")}</p>
            ) : null}
            <FormMessage />
          </FormItem>
        )}
      />

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label className="text-sm font-medium">{t("modelSources.fields.contextWindow")}</label>
          <Input
            value={draft.contextWindow}
            onChange={(event) => updateDraft({ contextWindow: event.target.value })}
            placeholder="e.g. 32768"
            inputMode="numeric"
          />
        </div>
        <div className="space-y-1">
          <label className="text-sm font-medium">{t("modelSources.fields.maxOutputTokens")}</label>
          <Input
            value={draft.maxOutputTokens}
            onChange={(event) => updateDraft({ maxOutputTokens: event.target.value })}
            placeholder="e.g. 4096"
            inputMode="numeric"
          />
        </div>
      </div>

      <div className="space-y-2">
        <div className="text-sm font-medium">{t("modelSources.fields.pricing")}</div>
        <p className="text-xs text-muted-foreground">
          {t("modelSources.fields.pricingDescription")}
        </p>
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("common.units.input")}</label>
            <Input
              value={draft.inputPer1M}
              onChange={(event) => updateDraft({ inputPer1M: event.target.value })}
              placeholder="0.00"
              inputMode="decimal"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("common.units.cached")}</label>
            <Input
              value={draft.cachedInputPer1M}
              onChange={(event) => updateDraft({ cachedInputPer1M: event.target.value })}
              placeholder="0.00"
              inputMode="decimal"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("common.units.output")}</label>
            <Input
              value={draft.outputPer1M}
              onChange={(event) => updateDraft({ outputPer1M: event.target.value })}
              placeholder="0.00"
              inputMode="decimal"
            />
          </div>
        </div>
      </div>

      <div className="space-y-2">
        <div className="text-sm font-medium">{t("modelSources.fields.audioPricing")}</div>
        <p className="text-xs text-muted-foreground">
          {t("modelSources.fields.audioPricingDescription")}
        </p>
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("modelSources.fields.perMinute")}</label>
            <Input
              value={draft.audioPerMinute}
              onChange={(event) => updateDraft({ audioPerMinute: event.target.value })}
              placeholder="0.00"
              inputMode="decimal"
            />
          </div>
        </div>
      </div>

      <div className="grid gap-2 sm:grid-cols-2">
        {CAPABILITY_TOGGLES.map(([key, labelKey]) => {
          const lockedValue = isGrok
            ? GROK_LOCKED_CAPABILITIES[key]
            : isCursor
              ? CURSOR_LOCKED_CAPABILITIES[key]
              : isGemini
                ? GEMINI_LOCKED_CAPABILITIES[key]
                : undefined;
          return (
            <label key={key} className="flex items-center gap-2 rounded-md border p-2 text-sm">
              <Checkbox
                checked={lockedValue ?? draft[key]}
                disabled={lockedValue !== undefined}
                onCheckedChange={(checked) =>
                  updateDraft({
                    [key]: checked === true,
                    ...(key === "supportsReasoning" && checked === true
                      ? {
                          reasoningEffortsInput:
                            draft.reasoningEffortsInput || DEFAULT_REASONING_EFFORTS.join(", "),
                          reasoningEfforts:
                            draft.reasoningEfforts.length > 0
                              ? draft.reasoningEfforts
                              : DEFAULT_REASONING_EFFORTS,
                          defaultReasoningEffort: draft.defaultReasoningEffort || "medium",
                        }
                      : {}),
                  })
                }
              />
              {t(labelKey)}
            </label>
          );
        })}
      </div>

      {draft.supportsReasoning ? (
        <div className="space-y-3 rounded-md border p-3">
          <div>
            <div className="text-sm font-medium">{t("modelSources.fields.reasoningEfforts")}</div>
            <p className="text-xs text-muted-foreground">
              {t("modelSources.fields.reasoningEffortsDescription")}
            </p>
          </div>

          <div className="space-y-1">
            <label className="text-xs text-muted-foreground" htmlFor="model-source-reasoning-efforts">
              {t("modelSources.fields.reasoningEfforts")}
            </label>
            <Input
              id="model-source-reasoning-efforts"
              aria-label={t("modelSources.fields.reasoningEfforts")}
              value={draft.reasoningEffortsInput}
              onChange={(event) => {
                const reasoningEffortsInput = event.target.value;
                const reasoningEfforts = parseReasoningEffortsInput(reasoningEffortsInput);
                updateDraft({
                  reasoningEffortsInput,
                  reasoningEfforts,
                  defaultReasoningEffort: reasoningEfforts.includes(draft.defaultReasoningEffort)
                    ? draft.defaultReasoningEffort
                    : (reasoningEfforts[0] ?? ""),
                });
              }}
              placeholder={t("modelSources.fields.reasoningEffortsPlaceholder")}
              autoComplete="off"
            />
          </div>

          <div className="space-y-1">
            <label
              className="text-xs text-muted-foreground"
              htmlFor="model-source-default-reasoning-effort"
            >
              {t("modelSources.fields.defaultReasoningEffort")}
            </label>
            <Select
              value={draft.defaultReasoningEffort}
              onValueChange={(value) => updateDraft({ defaultReasoningEffort: value })}
              disabled={draft.reasoningEfforts.length === 0}
            >
              <SelectTrigger
                id="model-source-default-reasoning-effort"
                aria-label={t("modelSources.fields.defaultReasoningEffort")}
                className="w-full"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {draft.reasoningEfforts.map((effort) => (
                  <SelectItem key={effort} value={effort}>
                    {effort}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      ) : null}
    </>
  );
}
