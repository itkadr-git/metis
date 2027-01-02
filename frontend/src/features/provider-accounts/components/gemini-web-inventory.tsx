import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { PaginationControls } from "@/features/dashboard/components/filters/pagination-controls";
import { type GeminiWebProfile, listGeminiWebProfiles, WEB_SESSION_STATES, type WebSessionState } from "@/features/provider-accounts/gemini-web-api";
import { ApiError } from "@/lib/api-client";
import { cn } from "@/lib/utils";
import { formatDateTimeInline } from "@/utils/formatters";

const columns = "grid-cols-[3.5rem_minmax(0,1fr)] items-center gap-x-3 gap-y-1 px-2 py-2 lg:grid-cols-[5rem_minmax(0,1fr)_11rem_12rem]";
const tones: Record<GeminiWebProfile["status"], string> = {
  unverified: "bg-muted-foreground",
  idle: "bg-emerald-500",
  busy: "bg-blue-500",
  missing: "bg-muted-foreground",
  expired: "bg-amber-500",
  unconfirmed: "bg-orange-500",
  closing: "bg-slate-400",
  cleanup_failed: "bg-red-500",
};

function SessionSnapshot({ profiles, search, selected, onSelect }: {
  profiles: GeminiWebProfile[];
  search: string;
  selected: WebSessionState | null;
  onSelect: (state: WebSessionState | null) => void;
}) {
  const { t } = useTranslation();
  const counts = new Map<GeminiWebProfile["status"], number>();
  for (const { status } of profiles) counts.set(status, (counts.get(status) ?? 0) + 1);
  const rows = selected ? profiles.filter((profile) => profile.status === selected) : profiles;
  return (
    <>
      <div role="group" aria-label={t("geminiWeb.filter")} className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant={selected ? "outline" : "default"} aria-pressed={!selected}
          className="h-auto min-h-9 text-xs" onClick={() => onSelect(null)}>
          {t("accounts.inventory.all")} <span className="tabular-nums">{profiles.length}</span>
        </Button>
        {WEB_SESSION_STATES.map((state) => {
          const count = counts.get(state) ?? 0;
          if (!count && selected !== state) return null;
          return (
            <Button key={state} type="button" size="sm" variant={selected === state ? "default" : "outline"}
              aria-pressed={selected === state} className="h-auto min-h-9 max-w-full whitespace-normal text-xs"
              onClick={() => onSelect(selected === state ? null : state)}>
              <span aria-hidden className={cn("size-2 shrink-0 rounded-full", tones[state])} />
              {t(`geminiWeb.${state}`)} <span data-testid="gemini-web-state-count" className="font-semibold tabular-nums">{count}</span>
            </Button>
          );
        })}
      </div>
      {selected && rows.length > 0 && <p className="text-sm text-muted-foreground">{t(`geminiWeb.hint.${selected}`)}</p>}
      <ProfilePage key={`${selected}:${search}`} profiles={rows} search={search} />
    </>
  );
}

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
      {(needle || !profiles.length) && (
        <p role="status" className="text-sm text-muted-foreground">
          {matches.length ? t("accounts.inventory.match", { found: matches.length, total: profiles.length }) : t("geminiWeb.noMatches")}
        </p>
      )}
      {matches.length > 0 && (
        <div className="rounded-lg border text-sm">
          <div className={`hidden bg-muted/40 text-xs font-medium text-muted-foreground lg:grid ${columns}`}>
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
                <time dateTime={profile.importedAt} className="col-start-2 text-xs text-muted-foreground lg:col-start-auto">
                  <span className="lg:sr-only">{t("geminiWeb.imported")}: </span>{formatDateTimeInline(profile.importedAt)}
                </time>
                <Badge variant="secondary" className="col-start-2 max-w-full whitespace-normal lg:col-start-auto">
                  <span aria-hidden className={cn("size-2 shrink-0 rounded-full", tones[profile.status])} />
                  {t(`geminiWeb.${profile.status}`)}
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
  const [selected, setSelected] = useState<WebSessionState | null>(null);
  const snapshot = query.isSuccess && query.isFetchedAfterMount && !query.isFetching ? query.data : undefined;
  const profiles = snapshot?.profiles;
  const updatedAt = new Date(query.dataUpdatedAt).toISOString();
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
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
            {snapshot?.sessionsEnabled !== undefined ? (
              <p>{t(snapshot.sessionsEnabled ? "geminiWeb.snapshot" : "geminiWeb.disabled")}</p>
            ) : profiles.length > 0 && <p>{t("geminiWeb.description")}</p>}
            <time className="text-xs tabular-nums" dateTime={updatedAt}>
              {t("reports.asOf", { time: formatDateTimeInline(updatedAt) })}
            </time>
          </div>
          {!profiles.length ? (
            <p className="text-sm text-muted-foreground">{t("geminiWeb.empty")}</p>
          ) : snapshot?.sessionsEnabled ? (
            <SessionSnapshot profiles={profiles} search={search} selected={selected} onSelect={setSelected} />
          ) : (
            <ProfilePage key={search} profiles={profiles} search={search} />
          )}
        </>
      )}
    </section>
  );
}
