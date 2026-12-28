import { useTranslation } from "react-i18next";

import type { ProviderAccount } from "@/features/provider-accounts/schemas";
import { formatDateTimeInline } from "@/utils/formatters";

export function CursorSourceSetupSummary({ setup }: { setup: ProviderAccount["sourceSetup"] }) {
  const { t } = useTranslation();
  const prefix = "providerAccounts.cursorSetup";

  if (setup?.status === "configured" && setup.sourceId && setup.models.length > 0) {
    return (
      <div className="space-y-1 whitespace-normal [overflow-wrap:anywhere]">
        <p className="font-medium">{t(`${prefix}.models`)}</p>
        <p className="max-h-32 overflow-y-auto font-mono text-xs">{setup.models.join(", ")}</p>
        {setup.lastSuccessAt && (
          <p className="text-muted-foreground">
            {t(`${prefix}.lastSuccess`, { time: formatDateTimeInline(setup.lastSuccessAt) })}
          </p>
        )}
        <p>{t(`${prefix}.assign`, { sourceId: setup.sourceId })}</p>
        <p className="text-muted-foreground">{t(`${prefix}.catalogOnly`)}</p>
      </div>
    );
  }

  const status = setup?.status ?? "not_synced";
  switch (status) {
    case "account_inactive":
    case "reauth_required":
    case "source_disabled":
    case "not_synced":
      return <p className="whitespace-normal">{t(`${prefix}.status.${status}`)}</p>;
    default:
      return <p className="whitespace-normal">{t(`${prefix}.status.review_required`)}</p>;
  }
}
