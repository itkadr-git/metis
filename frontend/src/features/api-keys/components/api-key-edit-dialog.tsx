import { useMemo, useReducer, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { useTranslation } from "react-i18next";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ExpiryPicker } from "@/features/api-keys/components/expiry-picker";
import { LimitRulesEditor } from "@/features/api-keys/components/limit-rules-editor";
import { AccountMultiSelect } from "@/features/api-keys/components/account-multi-select";
import { ModelMultiSelect } from "@/features/api-keys/components/model-multi-select";
import { ReasoningEffortsMultiSelect } from "@/features/api-keys/components/reasoning-efforts-multi-select";
import { UsageSectionsMultiSelect } from "@/features/api-keys/components/usage-sections-multi-select";
import { ModelSourceMultiSelect } from "@/features/model-sources/components/model-source-multi-select";
import { listApiKeys } from "@/features/api-keys/api";
import { SourcePolicySchema } from "@/features/api-keys/schemas";
import { useModelSources } from "@/features/model-sources/hooks/use-model-sources";
import { isSourcePolicyConflict } from "@/features/api-keys/source-policy";
import type {
  ApiKey,
  SourcePolicy,
  ApiKeyUpdateRequest,
  LimitRuleCreate,
  ReasoningEffortType,
  ServiceTierType,
  TrafficClass,
  TransportPolicyOverride,
} from "@/features/api-keys/schemas";
import { parseDate } from "@/utils/formatters";

import { hasLimitRuleChanges, normalizeLimitRules } from "./limit-rules-utils";

const TRANSPORT_POLICY_FOLLOW_GLOBAL = "follow_global";
const TRANSPORT_POLICY_LABELS = {
  smart: "apiKeys.transport.smart",
  always_http: "apiKeys.transport.alwaysHttp",
  always_websocket: "apiKeys.transport.alwaysWebsocket",
} as const;

type FormValues = {
  name: string;
  isActive: boolean;
};

export type ApiKeyEditDialogProps = {
  open: boolean;
  busy: boolean;
  apiKey: ApiKey | null;
  suggestedSourceId?: string;
  onOpenChange: (open: boolean) => void;
  onSubmit: (payload: ApiKeyUpdateRequest) => Promise<void>;
};

type ApiKeyEditFormProps = Pick<ApiKeyEditDialogProps, "busy" | "suggestedSourceId" | "onSubmit"> & {
  apiKey: ApiKey;
  onClose: () => void;
};

function limitsToCreateRules(apiKey: ApiKey): LimitRuleCreate[] {
  return apiKey.limits.map((l) => ({
    limitType: l.limitType,
    limitWindow: l.limitWindow,
    maxValue: l.maxValue,
    modelFilter: l.modelFilter,
  }));
}

function hasSelectionChange(initialIds: string[], nextIds: string[]): boolean {
  if (initialIds.length !== nextIds.length) {
    return true;
  }

  const initialIdSet = new Set(initialIds);
  return nextIds.some((accountId) => !initialIdSet.has(accountId));
}

type ApiKeyEditDraft = {
  selectedModels: string[];
  selectedAccountIds: string[];
  selectedSourceIds: string[];
  selectedReasoningEfforts: ReasoningEffortType[];
  clearSourceScope: boolean;
  usageSections: string;
  limitRules: LimitRuleCreate[];
  expiresAt: Date | null;
  applyToCodexModel: boolean;
  autoEnableAstraNotes: boolean;
  enforcedModel: string;
  enforcedReasoningEffort: string;
  enforcedServiceTier: string;
  trafficClass: TrafficClass;
  transportPolicyOverride: TransportPolicyOverride | null;
};

function createApiKeyEditDraft(apiKey: ApiKey): ApiKeyEditDraft {
  return {
    selectedModels: apiKey.allowedModels || [],
    selectedAccountIds: apiKey.assignedAccountIds,
    selectedSourceIds: apiKey.assignedSourceIds,
    selectedReasoningEfforts: apiKey.allowedReasoningEfforts || [],
    clearSourceScope: false,
    usageSections: apiKey.usageSections,
    limitRules: limitsToCreateRules(apiKey),
    expiresAt: parseDate(apiKey.expiresAt),
    applyToCodexModel: apiKey.applyToCodexModel,
    autoEnableAstraNotes: apiKey.autoEnableAstraNotes,
    enforcedModel: apiKey.enforcedModel || "",
    enforcedReasoningEffort: apiKey.enforcedReasoningEffort || "none",
    enforcedServiceTier: apiKey.enforcedServiceTier || "none",
    trafficClass: apiKey.trafficClass || "foreground",
    transportPolicyOverride: apiKey.transportPolicyOverride,
  };
}

function apiKeyEditDraftReducer(
  state: ApiKeyEditDraft,
  patch: Partial<ApiKeyEditDraft>,
): ApiKeyEditDraft {
  return { ...state, ...patch };
}

function settingsPayload(apiKey: ApiKey, values: FormValues, draft: ApiKeyEditDraft): ApiKeyUpdateRequest {
  const hasMalformedReasoningPolicy = apiKey.allowedReasoningEfforts?.length === 0;
  return {
    name: values.name,
    allowedModels: draft.selectedModels.length > 0 ? draft.selectedModels : null,
    applyToCodexModel: draft.applyToCodexModel,
    autoEnableAstraNotes: draft.autoEnableAstraNotes,
    enforcedModel: draft.enforcedModel.trim() ? draft.enforcedModel.trim() : null,
    enforcedReasoningEffort:
      draft.enforcedReasoningEffort === "none" ? null : draft.enforcedReasoningEffort as ReasoningEffortType,
    ...(draft.selectedReasoningEfforts.length > 0 ||
      (apiKey.allowedReasoningEfforts !== null && !hasMalformedReasoningPolicy)
      ? { allowedReasoningEfforts: draft.selectedReasoningEfforts.length > 0 ? draft.selectedReasoningEfforts : null }
      : {}),
    enforcedServiceTier: draft.enforcedServiceTier === "none" ? null : draft.enforcedServiceTier as ServiceTierType,
    trafficClass: draft.trafficClass,
    transportPolicyOverride: draft.transportPolicyOverride,
    usageSections: draft.usageSections,
    expiresAt: draft.expiresAt?.toISOString() ?? null,
    isActive: values.isActive,
  };
}

function ApiKeyEditForm({ apiKey: initialKey, suggestedSourceId, busy, onSubmit, onClose }: ApiKeyEditFormProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [apiKey, setApiKey] = useState(initialKey);
  const { modelSourcesQuery } = useModelSources();
  const sourceNames = new Map(modelSourcesQuery.data?.sources.map((source) => [source.id, source.name]));
  const sourceList = (ids: string[]) => ids.map((id) => sourceNames.has(id) ? `${sourceNames.get(id)} (${id})` : id).join(", ") || t("common.options.none");
  const scopeLabel = (scoped: boolean, ids: string[]) => !scoped
    ? t("apiKeys.sourceReview.unrestricted")
    : ids.length === 0 ? t("apiKeys.sourceReview.denyAll") : t("apiKeys.sourceReview.restricted", { sources: sourceList(ids) });
  const formSchema = z.object({
    name: z.string().min(1, t("apiKeys.validation.nameRequired")),
    isActive: z.boolean(),
  });
  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      name: apiKey.name,
      isActive: apiKey.isActive,
    },
  });

  const initialLimitRules = useMemo(() => limitsToCreateRules(apiKey), [apiKey]);
  const [draft, updateDraft] = useReducer(apiKeyEditDraftReducer, apiKey, (key) => {
    const initial = createApiKeyEditDraft(key);
    if (suggestedSourceId && !initial.selectedSourceIds.includes(suggestedSourceId)) {
      initial.selectedSourceIds = [...initial.selectedSourceIds, suggestedSourceId];
    }
    return initial;
  });
  const hasMalformedReasoningPolicy = apiKey.allowedReasoningEfforts?.length === 0;

  const [reviewedConflict, setReviewedConflict] = useState(false);
  const [conflict, setConflict] = useState<{ fresh: ApiKey | null; loading: boolean } | null>(null);
  const selectionChanged = hasSelectionChange(apiKey.assignedSourceIds, draft.selectedSourceIds);
  const emptyScopedSelection = apiKey.sourceAssignmentScopeEnabled && draft.selectedSourceIds.length === 0;
  const sourceChanged = selectionChanged || (emptyScopedSelection && draft.clearSourceScope);
  const needsClearConfirmation = emptyScopedSelection && selectionChanged && !draft.clearSourceScope;
  const addedSources = draft.selectedSourceIds.filter((id) => !apiKey.assignedSourceIds.includes(id));
  const removedSources = apiKey.assignedSourceIds.filter((id) => !draft.selectedSourceIds.includes(id));

  const refreshConflict = async () => {
    setConflict({ fresh: null, loading: true });
    try {
      const keys = await listApiKeys();
      queryClient.setQueryData(["api-keys", "list"], keys);
      setConflict({ fresh: keys.find((key) => key.id === apiKey.id) ?? null, loading: false });
    } catch {
      setConflict({ fresh: null, loading: false });
    }
  };

  const reviewFreshPolicy = (fresh: ApiKey) => {
    // Reapply membership changes only; retain concurrent additions and removals.
    const selectedSourceIds = [...new Set([
      ...fresh.assignedSourceIds.filter((id) => !removedSources.includes(id)),
      ...addedSources,
    ])];
    setApiKey(fresh);
    form.reset({ name: fresh.name, isActive: fresh.isActive });
    updateDraft({ ...createApiKeyEditDraft(fresh), selectedSourceIds });
    setReviewedConflict(true);
    setConflict(null);
  };

  const handleSubmit = async (values: FormValues) => {
    if (conflict || needsClearConfirmation) return;
    const normalizedLimits = normalizeLimitRules(draft.limitRules);
    const reviewingSources = sourceChanged || reviewedConflict || !!suggestedSourceId;
    const shouldSubmitAssignedAccountIds =
      hasSelectionChange(apiKey.assignedAccountIds, draft.selectedAccountIds) ||
      (!reviewingSources && apiKey.accountAssignmentScopeEnabled && draft.selectedAccountIds.length === 0);
    const payload = settingsPayload(apiKey, values, draft);
    if (reviewingSources) {
      const originalSettings = settingsPayload(apiKey, apiKey, createApiKeyEditDraft(apiKey));
      for (const field of Object.keys(payload) as (keyof ApiKeyUpdateRequest)[]) {
        const before = originalSettings[field];
        const after = payload[field];
        if (before === after || (Array.isArray(before) && Array.isArray(after) && !hasSelectionChange(before as string[], after as string[]))) {
          delete payload[field];
        }
      }
    }
    if (shouldSubmitAssignedAccountIds) {
      payload.assignedAccountIds = draft.selectedAccountIds;
    }
    if (sourceChanged) {
      payload.assignedSourceIds = draft.selectedSourceIds;
      payload.expectedSourcePolicy = SourcePolicySchema.parse(apiKey);
    }
    if (hasLimitRuleChanges(initialLimitRules, draft.limitRules)) {
      payload.limits = normalizedLimits;
    }
    if (reviewingSources && Object.keys(payload).length === 0) {
      onClose();
      return;
    }
    try {
      await onSubmit(payload);
    } catch (error) {
      if (isSourcePolicyConflict(error)) {
        await refreshConflict();
      }
      return;
    }
    onClose();
  };

  const policySummary = (policy: SourcePolicy) => (
    <ul className="space-y-0.5 break-words">
      <li>{scopeLabel(policy.sourceAssignmentScopeEnabled, policy.assignedSourceIds)}</li>
      <li>{t("apiKeys.form.allowedModels")}: {policy.allowedModels === null ? t("apiKeys.modelSelect.all") : policy.allowedModels.join(", ") || t("common.options.none")}</li>
      <li>{t("apiKeys.form.enforcedModel")}: {policy.enforcedModel ?? t("common.options.none")}</li>
      <li>{t("apiKeys.table.status")}: {policy.isActive ? t("common.states.active") : t("common.states.disabled")}</li>
    </ul>
  );

  return (
    <Form {...form}>
      <form className="flex min-h-0 flex-1 flex-col" onSubmit={form.handleSubmit(handleSubmit)}>
        <div
          hidden={!!conflict}
          data-testid="api-key-edit-scroll-region"
          className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-4 sm:px-6"
        >
        <fieldset disabled={busy || form.formState.isSubmitting || !!conflict} className="grid min-w-0 grid-cols-1 gap-x-6 sm:grid-cols-2">
          {/* Left column — General */}
          <div className="min-w-0 space-y-3 pl-1 pr-2">
            <h4 className="sticky top-0 bg-background pb-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground">{t("apiKeys.form.general")}</h4>

            <FormField
              control={form.control}
              name="name"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t("apiKeys.form.name")}</FormLabel>
                  <FormControl>
                    <Input {...field} autoComplete="off" />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.allowedModels")}</div>
              <p className="text-xs text-muted-foreground">{t("apiKeys.form.allowedModelsHint")}</p>
              <ModelMultiSelect value={draft.selectedModels} onChange={(selectedModels) => updateDraft({ selectedModels })} />
            </div>

            <div className="flex items-center gap-2 rounded-md border p-2 text-sm">
              <Checkbox
                id="edit-api-key-apply-to-codex-model"
                checked={draft.applyToCodexModel}
                onCheckedChange={(checked) => updateDraft({ applyToCodexModel: checked === true })}
              />
              <label htmlFor="edit-api-key-apply-to-codex-model" className="cursor-pointer">
                {t("apiKeys.form.applyToCodexModel")}
              </label>
            </div>

            <div className="flex items-start gap-2 rounded-md border p-2 text-sm">
              <Checkbox
                id="edit-api-key-astra-notes"
                className="mt-0.5"
                checked={draft.autoEnableAstraNotes}
                onCheckedChange={(checked) => updateDraft({ autoEnableAstraNotes: checked === true })}
                aria-describedby="edit-api-key-astra-notes-description"
              />
              <div className="space-y-1">
                <label htmlFor="edit-api-key-astra-notes" className="cursor-pointer">
                  {t("apiKeys.form.astraNotes")}
                </label>
                <p id="edit-api-key-astra-notes-description" className="text-xs text-muted-foreground">
                  {t("apiKeys.form.astraNotesDescription")}
                </p>
              </div>
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.assignedAccounts")}</div>
              <AccountMultiSelect value={draft.selectedAccountIds} onChange={(selectedAccountIds) => updateDraft({ selectedAccountIds })} />
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.assignedModelSources")}</div>
              <ModelSourceMultiSelect
                value={draft.selectedSourceIds}
                placeholder={emptyScopedSelection && !draft.clearSourceScope
                  ? t(selectionChanged ? "apiKeys.sourceReview.confirmClear" : "apiKeys.sourceReview.denyAll")
                  : undefined}
                onChange={(selectedSourceIds) => updateDraft({ selectedSourceIds, clearSourceScope: false })}
              />
              <div className="space-y-1 rounded-md border p-2 text-xs break-words" aria-live="polite">
                <p>{t("apiKeys.sourceReview.current")}: {scopeLabel(apiKey.sourceAssignmentScopeEnabled, apiKey.assignedSourceIds)}</p>
                {sourceChanged ? (
                  <>
                    <p>{t("apiKeys.sourceReview.proposed")}: {scopeLabel(draft.selectedSourceIds.length > 0, draft.selectedSourceIds)}</p>
                    {addedSources.length > 0 && <p>{t("apiKeys.sourceReview.added")}: {sourceList(addedSources)}</p>}
                    {removedSources.length > 0 && <p>{t("apiKeys.sourceReview.removed")}: {sourceList(removedSources)}</p>}
                    {!apiKey.sourceAssignmentScopeEnabled && draft.selectedSourceIds.length > 0 && <p className="text-destructive">{t("apiKeys.sourceReview.narrowing")}</p>}
                  </>
                ) : null}
                {emptyScopedSelection ? (
                  <>
                    <p className="text-destructive">{t(selectionChanged || draft.clearSourceScope ? "apiKeys.sourceReview.clearWarning" : "apiKeys.sourceReview.denyAllWarning")}</p>
                    <div className="flex items-center gap-2">
                      <Checkbox
                        id="edit-api-key-clear-source-scope"
                        checked={draft.clearSourceScope}
                        onCheckedChange={(checked) => updateDraft({ clearSourceScope: checked === true })}
                      />
                      <label htmlFor="edit-api-key-clear-source-scope" className="cursor-pointer">
                        {t("apiKeys.form.removeSourceRestriction")}
                      </label>
                    </div>
                  </>
                ) : null}
              </div>
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.usageSections")}</div>
              <UsageSectionsMultiSelect value={draft.usageSections} onChange={(usageSections) => updateDraft({ usageSections })} />
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.enforcedModel")}</div>
              <Input
                value={draft.enforcedModel}
                onChange={(e) => updateDraft({ enforcedModel: e.target.value })}
                placeholder="e.g. gpt-5.3-codex"
                autoComplete="off"
              />
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.enforcedReasoning")}</div>
              <Select
                value={draft.enforcedReasoningEffort}
                disabled={draft.selectedReasoningEfforts.length > 0 || hasMalformedReasoningPolicy}
                onValueChange={(enforcedReasoningEffort) => updateDraft({ enforcedReasoningEffort, selectedReasoningEfforts: [] })}
              >
                <SelectTrigger>
                  <SelectValue placeholder={t("common.options.none")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("common.options.none")}</SelectItem>
                  <SelectItem value="minimal">{t("common.reasoning.minimal")}</SelectItem>
                  <SelectItem value="low">{t("common.reasoning.low")}</SelectItem>
                  <SelectItem value="medium">{t("common.reasoning.medium")}</SelectItem>
                  <SelectItem value="high">{t("common.reasoning.high")}</SelectItem>
                  <SelectItem value="xhigh">{t("common.reasoning.xhigh")}</SelectItem>
                  <SelectItem value="max">{t("common.reasoning.max")}</SelectItem>
                  <SelectItem value="ultra">{t("common.reasoning.ultra")}</SelectItem>
                  <SelectItem value="persistent">{t("common.reasoning.persistent")}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.allowedReasoningEfforts")}</div>
              <ReasoningEffortsMultiSelect
                value={draft.selectedReasoningEfforts}
                disabled={draft.enforcedReasoningEffort !== "none"}
                onChange={(selectedReasoningEfforts) => updateDraft({
                  selectedReasoningEfforts,
                  enforcedReasoningEffort: selectedReasoningEfforts.length > 0 ? "none" : draft.enforcedReasoningEffort,
                })}
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="edit-api-key-enforced-service-tier" className="text-sm font-medium">
                {t("apiKeys.form.enforcedServiceTier")}
              </label>
              <Select value={draft.enforcedServiceTier} onValueChange={(enforcedServiceTier) => updateDraft({ enforcedServiceTier })}>
                <SelectTrigger id="edit-api-key-enforced-service-tier">
                  <SelectValue placeholder={t("common.options.none")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("common.options.none")}</SelectItem>
                  <SelectItem value="auto">{t("common.serviceTier.auto")}</SelectItem>
                  <SelectItem value="default">{t("common.serviceTier.default")}</SelectItem>
                  <SelectItem value="priority">{t("common.serviceTier.priority")}</SelectItem>
                  <SelectItem value="flex">{t("common.serviceTier.flex")}</SelectItem>
                  <SelectItem value="ultrafast">{t("common.serviceTier.ultrafast")}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <label className="text-sm font-medium" htmlFor="edit-api-key-traffic-class">
                {t("apiKeys.form.trafficClass")}
              </label>
              <Select value={draft.trafficClass} onValueChange={(value) => updateDraft({ trafficClass: value as TrafficClass })}>
                <SelectTrigger id="edit-api-key-traffic-class">
                  <SelectValue placeholder={t("common.traffic.foreground")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="foreground">{t("common.traffic.foreground")}</SelectItem>
                  <SelectItem value="opportunistic">{t("common.traffic.opportunistic")}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <label className="text-sm font-medium" htmlFor="edit-api-key-transport-policy">
                {t("apiKeys.form.httpClientRouting")}
              </label>
              <Select
                value={draft.transportPolicyOverride ?? TRANSPORT_POLICY_FOLLOW_GLOBAL}
                onValueChange={(value) =>
                  updateDraft({
                    transportPolicyOverride:
                      value === TRANSPORT_POLICY_FOLLOW_GLOBAL ? null : value as TransportPolicyOverride,
                  })
                }
              >
                <SelectTrigger
                  id="edit-api-key-transport-policy"
                  className="min-h-9 w-full text-left whitespace-normal data-[size=default]:h-auto *:data-[slot=select-value]:line-clamp-none"
                >
                  <SelectValue placeholder={t("apiKeys.transport.followGlobal")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={TRANSPORT_POLICY_FOLLOW_GLOBAL}>{t("apiKeys.transport.followGlobal")}</SelectItem>
                  {Object.entries(TRANSPORT_POLICY_LABELS).map(([value, label]) => (
                    <SelectItem key={value} value={value}>
                      {t(label)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <div className="text-sm font-medium">{t("apiKeys.form.expiry")}</div>
              <ExpiryPicker value={draft.expiresAt} onChange={(expiresAt) => updateDraft({ expiresAt })} />
            </div>

            <FormField
              control={form.control}
              name="isActive"
              render={({ field }) => (
                <div className="flex items-center justify-between rounded-md border p-2">
                  <span className="text-sm">{t("common.states.active")}</span>
                  <Switch checked={field.value} onCheckedChange={field.onChange} />
                </div>
              )}
            />
          </div>

          {/* Right column — Limits */}
          <div className="min-w-0 space-y-3 pl-1 pr-2 max-sm:mt-3 max-sm:border-t max-sm:pt-3">
            <h4 className="sticky top-0 bg-background pb-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground">{t("apiKeys.form.limits")}</h4>
            <LimitRulesEditor rules={draft.limitRules} onChange={(limitRules) => updateDraft({ limitRules })} />

            {apiKey.limits.length > 0 ? (
              <div className="space-y-1">
                <div className="text-xs font-medium text-muted-foreground">{t("apiKeys.form.currentUsage")}</div>
                <div className="space-y-1">
                  {apiKey.limits.map((limit) => (
                    <LimitUsageBar key={limit.id} limit={limit} />
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        </fieldset>
        </div>

        {conflict && (
          <div role="alert" className="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-4 pb-4 text-sm [overflow-wrap:anywhere] sm:px-6">
            <p className="font-medium text-destructive">{t("apiKeys.sourceReview.conflict")}</p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1 rounded-md border p-3">
                <p className="font-medium">{t("apiKeys.sourceReview.previous")}</p>
                {policySummary(apiKey)}
              </div>
              {conflict.fresh && (
                <div className="space-y-1 rounded-md border p-3">
                  <p className="font-medium">{t("apiKeys.sourceReview.fresh")}</p>
                  {policySummary(conflict.fresh)}
                </div>
              )}
            </div>
            {conflict.fresh && <p>{t("apiKeys.sourceReview.rebaseExplanation")}</p>}
          </div>
        )}
        <DialogFooter className="shrink-0 border-t px-4 py-3 sm:px-6">
          {conflict && (
            <Button
              type="button"
              variant="outline"
              className="h-auto min-h-9 min-w-0 shrink whitespace-normal"
              disabled={conflict.loading}
              onClick={() => conflict.fresh ? reviewFreshPolicy(conflict.fresh) : void refreshConflict()}
            >
              {conflict.fresh
                ? t("apiKeys.sourceReview.reviewAgain")
                : t(conflict.loading ? "apiKeys.sourceReview.refreshing" : "apiKeys.sourceReview.refreshFailed")}
            </Button>
          )}
          <Button type="submit" disabled={busy || form.formState.isSubmitting || !!conflict || needsClearConfirmation}>
            {t("common.actions.save")}
          </Button>
        </DialogFooter>
      </form>
    </Form>
  );
}

function LimitUsageBar({ limit }: { limit: ApiKey["limits"][number] }) {
  const { t } = useTranslation();
  const isCost = limit.limitType === "cost_usd";
  const percent = limit.maxValue > 0 ? Math.min(100, (limit.currentValue / limit.maxValue) * 100) : 0;
  const current = isCost ? `$${(limit.currentValue / 1_000_000).toFixed(2)}` : formatTokenCount(limit.currentValue);
  const max = isCost ? `$${(limit.maxValue / 1_000_000).toFixed(2)}` : formatTokenCount(limit.maxValue);
  const typeLabel = t(`apiKeys.limitTypes.${limit.limitType}`);
  const windowLabel = t(`apiKeys.limitWindows.${limit.limitWindow}`);
  const modelLabel = limit.modelFilter || t("apiKeys.modelSelect.all");

  return (
    <div className="rounded border p-1.5">
      <div className="flex items-center justify-between text-xs">
        <span className="text-muted-foreground">
          {typeLabel} ({windowLabel}, {modelLabel})
        </span>
        <span className="tabular-nums">
          {current} / {max}
        </span>
      </div>
      <div className="mt-1 h-1.5 w-full rounded-full bg-muted">
        <div
          className={`h-full rounded-full ${percent >= 90 ? "bg-destructive" : "bg-primary"}`}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  );
}

function formatTokenCount(n: number): string {
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1)}B`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

export function ApiKeyEditDialog({ open, busy, apiKey, suggestedSourceId, onOpenChange, onSubmit }: ApiKeyEditDialogProps) {
  const { t } = useTranslation();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-clip p-0 sm:max-w-3xl">
        <DialogHeader className="shrink-0 px-4 pt-5 pr-12 pb-3 sm:px-6 sm:pr-12">
          <DialogTitle>{t("apiKeys.editDialog.title")}</DialogTitle>
          <DialogDescription>{t("apiKeys.editDialog.description")}</DialogDescription>
        </DialogHeader>

        {apiKey ? (
          <ApiKeyEditForm
            key={`${apiKey.id}:${suggestedSourceId ?? ""}:${open ? "open" : "closed"}`}
            apiKey={apiKey}
            suggestedSourceId={suggestedSourceId}
            busy={busy}
            onSubmit={onSubmit}
            onClose={() => onOpenChange(false)}
          />
        ) : (
          <p className="text-sm text-muted-foreground">{t("apiKeys.editDialog.selectKey")}</p>
        )}
      </DialogContent>
    </Dialog>
  );
}
