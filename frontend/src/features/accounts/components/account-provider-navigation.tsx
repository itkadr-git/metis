import { LockKeyhole, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { AccountScope, ProviderInventory } from "@/features/provider-accounts/hooks/use-provider-inventory";
import { PROVIDER_ACCOUNT_PROVIDERS } from "@/features/provider-accounts/schemas";
import { cn } from "@/lib/utils";

type NavigationProps = {
  inventory: ProviderInventory;
  codexCount: number | undefined;
  scope: AccountScope;
  webAccess: boolean;
  onChange: (scope: AccountScope) => void;
  search: string;
  onSearch: (value: string) => void;
};

export function AccountProviderNavigation({
  inventory, codexCount, scope, webAccess, onChange, search, onSearch,
}: NavigationProps) {
  const { t } = useTranslation();
  const webSearch = webAccess && scope === "gemini";
  const { accounts, canRead, canWrite, offersOnboarding } = inventory;
  const total = codexCount !== undefined && accounts ? codexCount + accounts.length : undefined;
  const choices = [
    { value: "all" as const, label: t("accounts.inventory.all"), count: total, locked: false },
    { value: "codex" as const, label: "ChatGPT / Codex", count: codexCount, locked: false },
    ...PROVIDER_ACCOUNT_PROVIDERS.map(({ value, labelKey }) => ({
      value,
      label: t(labelKey),
      count: accounts?.filter((item) => item.provider === value).length,
      locked: !!accounts && (!canWrite || !offersOnboarding(value)),
    })),
  ];
  const lockLabel = t(canWrite ? "accounts.inventory.limited" : "accounts.inventory.readOnly");
  return (
    <div className="min-w-0 space-y-3" data-testid="account-provider-navigation">
      {canRead ? (
        <div role="group" aria-label={t("accounts.inventory.label")} className="flex flex-wrap gap-2">
          {choices.map(({ value, label, count, locked }) => (
            <Button
              key={value}
              data-testid={`provider-tab-${value}`}
              type="button"
              size="sm"
              aria-pressed={scope === value}
              variant={scope === value ? "default" : "outline"}
              className="h-auto min-h-9 max-w-full gap-2 rounded-full px-3 whitespace-normal"
              onClick={() => { if (scope !== value) onChange(value); }}
            >
              {label}{webAccess && value === "gemini" && " Web"}
              <span className={cn("inline-flex items-center gap-1 rounded-full px-2 text-xs tabular-nums", scope === value ? "bg-white/20" : "bg-muted")}>
                {webAccess && value === "gemini" && "API "}{count ?? "—"}
                {locked && <span title={lockLabel}><LockKeyhole className="size-3" /><span className="sr-only">{lockLabel}</span></span>}
              </span>
            </Button>
          ))}
        </div>
      ) : <p className="text-sm text-muted-foreground">{t("accounts.inventory.noAccess")}</p>}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="relative w-full min-w-0 sm:max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            aria-label={t(webSearch ? "geminiWeb.search" : "accounts.inventory.search")}
            placeholder={t(webSearch ? "geminiWeb.placeholder" : "accounts.list.searchPlaceholder")}
            autoComplete="off"
            value={search}
            onChange={(event) => onSearch(event.target.value)}
            className="pl-9 pr-10"
          />
          {search && (
            <Button type="button" variant="ghost" size="icon" className="absolute top-0 right-0 size-9"
              aria-label={t("accounts.inventory.clear")} onClick={() => onSearch("")}>
              <X />
            </Button>
          )}
        </div>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {t(webSearch ? "geminiWeb.apiCount" : "accounts.inventory.saved")}: <span className="font-medium text-foreground tabular-nums">
            {choices.find((item) => item.value === scope)?.count ?? "—"}
          </span>
        </p>
      </div>
    </div>
  );
}
