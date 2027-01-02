import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { PaginationControls } from "@/features/dashboard/components/filters/pagination-controls";
import { type GeminiWebProfile, listGeminiWebProfiles } from "@/features/provider-accounts/gemini-web-api";
import { ApiError } from "@/lib/api-client";
import { formatDateTimeInline } from "@/utils/formatters";

const columns = "grid-cols-[3.5rem_minmax(0,1fr)] items-center gap-x-3 gap-y-1 px-2 py-2 md:grid-cols-[5.5rem_minmax(0,1fr)_12rem_11rem]";

function ProfilePage({ profiles, search }: { profiles: GeminiWebProfile[]; search: string }) {
  const { t } = useTranslation();
  const [limit, setLimit] = useState(10);
  const [offset, setOffset] = useState(0);
  const needle = search.trim().toLowerCase();
  const number = /^#?\d+$/.test(needle) ? Number(needle.replace(/^#/, "")) : null;
  const matches = profiles.filter((profile) => number === null
    ? profile.email.toLowerCase().includes(needle) : profile.number === number);
  const start = Math.min(offset, Math.max(0, Math.ceil(matches.length / limit) - 1) * limit);
  return (
    <>
      {needle && (
        <p role="status" className="text-sm text-muted-foreground">
          {matches.length ? t("accounts.inventory.match", { found: matches.length, total: profiles.length }) : t("geminiWeb.noMatches")}
        </p>
      )}
      {matches.length > 0 && (
        <div className="rounded-lg border text-sm">
          <div className={`hidden bg-muted/40 text-xs font-medium text-muted-foreground md:grid ${columns}`}>
            <span>{t("geminiWeb.number")}</span>
            <span>{t("providerAccounts.table.email")}</span>
            <span>{t("geminiWeb.imported")}</span>
            <span>{t("providerAccounts.table.state")}</span>
          </div>
          <ul className="divide-y">
            {matches.slice(start, start + limit).map((profile) => (
              <li key={profile.number} data-testid="gemini-web-profile" className={`grid ${columns}`}>
                <span className="break-all font-medium tabular-nums"><span className="sr-only">{t("geminiWeb.number")} </span>#{profile.number}</span>
                <span className="[overflow-wrap:anywhere]">{profile.email}</span>
                <time dateTime={profile.importedAt} className="col-start-2 text-xs text-muted-foreground md:col-start-auto">
                  <span className="md:sr-only">{t("geminiWeb.imported")}: </span>{formatDateTimeInline(profile.importedAt)}
                </time>
                <Badge variant="secondary" className="col-start-2 max-w-full whitespace-normal md:col-start-auto">
                  {t("geminiWeb.unverified")}
                </Badge>
              </li>
            ))}
          </ul>
        </div>
      )}
      {matches.length > 10 && (
        <div className="[&>div]:flex-wrap [&>div]:justify-center max-sm:[&>div]:mx-auto max-sm:[&>div]:max-w-52 sm:[&>div]:justify-end">
          <PaginationControls total={matches.length} limit={limit} offset={start} hasMore={start + limit < matches.length}
            onLimitChange={(value) => { setOffset(0); setLimit(value); }} onOffsetChange={setOffset} />
        </div>
      )}
    </>
  );
}

export function GeminiWebInventory({ operatorId, search }: { operatorId: string; search: string }) {
  const { t } = useTranslation();
  const query = useQuery({
    queryKey: ["gemini-web-profiles", operatorId],
    queryFn: ({ signal }) => listGeminiWebProfiles(signal),
    gcTime: 0,
    staleTime: 0,
    retry: false,
    networkMode: "always",
    refetchOnMount: "always",
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
  const profiles = query.isSuccess && query.isFetchedAfterMount && !query.isFetching ? query.data : undefined;
  const denied = query.error instanceof ApiError && query.error.status === 403;
  const refresh = () => void query.refetch({ cancelRefetch: false });
  return (
    <section data-testid="gemini-web-inventory" aria-label={t("geminiWeb.title")} className="min-w-0 space-y-3 rounded-xl border bg-card p-3 sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex flex-wrap items-center gap-2 font-semibold">
          {t("geminiWeb.title")}
          <span data-testid="gemini-web-total" className="rounded-full bg-muted px-2 text-sm tabular-nums">{profiles?.length ?? "—"}</span>
        </h2>
        {!query.isError && (
          <Button type="button" size="sm" variant="outline" disabled={query.isFetching} onClick={refresh}>
            <RefreshCw className="size-4" />{t("geminiWeb.refresh")}
          </Button>
        )}
      </div>
      {query.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-destructive">
          {t(denied ? "geminiWeb.denied" : "geminiWeb.error")}
          <Button type="button" size="sm" variant="outline" disabled={query.isFetching} onClick={refresh}>{t("common.actions.retry")}</Button>
        </div>
      ) : !profiles ? (
        <div role="status" className="space-y-2 text-sm text-muted-foreground">
          {t("geminiWeb.loading")}<Skeleton className="h-8 w-full" />
        </div>
      ) : !profiles.length ? (
        <p className="text-sm text-muted-foreground">{t("geminiWeb.empty")}</p>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">{t("geminiWeb.description")}</p>
          <ProfilePage key={search} profiles={profiles} search={search} />
        </>
      )}
    </section>
  );
}
