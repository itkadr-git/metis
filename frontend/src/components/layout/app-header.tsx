import { useQuery } from "@tanstack/react-query";
import {
  ChevronRight, Eye, EyeOff, LogIn, LogOut, Menu, PanelLeft, PanelLeftClose, PanelLeftOpen,
  PanelTop, ShieldAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router-dom";

import { MetisLogo } from "@/components/brand/metis-logo";
import { AccountMenu } from "@/components/layout/account-menu";
import { LanguageToggle, LanguageToggleMobile } from "@/components/layout/language-toggle";
import { ADVANCED_NAV_ITEMS, CORE_NAV_ITEMS } from "@/components/layout/nav-items";
import { WorkspaceNav, type NavigationMode } from "@/components/layout/workspace-nav";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { listAccounts } from "@/features/accounts/api";
import { hasPermission, useAuthStore } from "@/features/auth/hooks/use-auth";
import { getSettings } from "@/features/settings/api";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { readPreference, savePreference } from "@/lib/appearance-storage";
import { cn } from "@/lib/utils";

export type AppHeaderProps = {
  onLogout: () => void;
  onAdminLogin?: () => void;
  showAdminLogin?: boolean;
  showLogout?: boolean;
  className?: string;
};

const STORAGE_KEY = "metis-navigation";

function initialMode(): NavigationMode {
  const mode = readPreference(STORAGE_KEY);
  return mode === "rail" || mode === "top" ? mode : "sidebar";
}

function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <Link to="/dashboard" aria-label="Metis" className="inline-flex shrink-0 items-center gap-2.5 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-teal-400">
      <span className="grid size-8 place-items-center rounded-[10px] bg-teal-300 text-[#0e3039]">
        <MetisLogo size={23} />
      </span>
      <span className={compact ? "sr-only" : "text-xl font-semibold tracking-tight"}>Metis</span>
    </Link>
  );
}

export function AppHeader({
  onLogout,
  onAdminLogin,
  showAdminLogin = false,
  showLogout = true,
  className,
}: AppHeaderProps) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const [mode, setMode] = useState(initialMode);
  const [mobileOpen, setMobileOpen] = useState(false);
  const permissions = useAuthStore((state) => state.permissions);
  const tier = useAuthStore((state) => state.tier);
  const user = useAuthStore((state) => state.user);
  const breakGlassSession = useAuthStore((state) => state.breakGlassSession);
  const showAccountMenu = tier !== "individual" && user !== null;
  const blurred = usePrivacyStore((s) => s.blurred);
  const togglePrivacy = usePrivacyStore((s) => s.toggle);
  const PrivacyIcon = blurred ? EyeOff : Eye;
  const { data: accounts = [] } = useQuery({
    queryKey: ["accounts", "list"],
    queryFn: listAccounts,
    enabled: hasPermission(permissions, "accounts:read"),
    select: (data) => data.accounts,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    staleTime: 30_000,
  });
  const { data: settings } = useQuery({
    queryKey: ["settings", "detail"],
    queryFn: getSettings,
  });
  const credits = accounts.reduce((total, account) => total + Math.max(0, account.availableResetCredits ?? 0), 0);
  const badge = settings?.showResetCreditBadges === false || !credits ? null : credits > 99 ? "99+" : String(credits);
  const privacyLabel = blurred ? t("nav.showEmails") : t("nav.hideEmails");
  const top = mode === "top";
  const compact = mode === "rail";
  const collapseLabel = t(compact ? "nav.expand" : "nav.collapse");
  const switchLabel = t(top ? "nav.toSide" : "nav.toTop");
  const active = [...CORE_NAV_ITEMS, ...ADVANCED_NAV_ITEMS].find(
    (item) => hasPermission(permissions, item.requires) && (pathname === item.to || pathname.startsWith(`${item.to}/`)),
  );

  function changeMode(next: NavigationMode) {
    setMode(next);
    savePreference(STORAGE_KEY, next);
  }

  useEffect(() => {
    if (!mobileOpen) return;
    const desktop = window.matchMedia("(min-width: 64rem)");
    const closeOnDesktop = () => { if (desktop.matches) setMobileOpen(false); };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, [mobileOpen]);

  return (
    <>
      <a
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
        className="sr-only z-50 rounded-lg bg-card p-3 text-sm focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        {t("nav.skip")}
      </a>
      {!top && (
        <aside
          aria-label={t("nav.navigation")}
          data-navigation={mode}
          className="fixed inset-y-3 left-3 z-30 hidden w-[calc(var(--metis-nav)-1rem)] flex-col overflow-y-auto rounded-2xl border border-white/10 bg-[#102a38] p-3 text-slate-50 shadow-sm lg:flex dark:bg-[#10212b]"
        >
          <div className={cn("mb-6 flex h-11 shrink-0 items-center", compact ? "justify-center" : "px-2")}>
            <Brand compact={compact} />
          </div>
          <WorkspaceNav mode={mode} resetBadge={badge} />
          <div className="mt-auto pt-6">
            <button
              type="button"
              aria-label={collapseLabel}
              title={collapseLabel}
              aria-expanded={!compact}
              onClick={() => changeMode(compact ? "sidebar" : "rail")}
              className={cn("flex min-h-10 w-full items-center gap-2 rounded-lg text-left text-xs font-medium text-slate-300 outline-none hover:bg-white/10 hover:text-white focus-visible:ring-2 focus-visible:ring-teal-300", compact ? "justify-center" : "px-3")}
            >
              {compact ? <PanelLeftOpen className="size-4" /> : (
                <>
                  <PanelLeftClose className="size-4 shrink-0" />
                  {collapseLabel}
                </>
              )}
            </button>
          </div>
        </aside>
      )}
      <header className={cn("sticky top-0 z-20 border-b bg-card/95 px-3 backdrop-blur-md sm:px-6", className)}>
        <div className="mx-auto flex min-h-14 w-full max-w-[1500px] items-center justify-between gap-2 py-2">
          {top ? (
            <>
              <div className="hidden lg:flex"><Brand /></div>
              <div className="hidden lg:block"><WorkspaceNav mode="top" resetBadge={badge} /></div>
            </>
          ) : (
            <div className="hidden min-w-0 items-center gap-2 text-sm lg:flex">
              <span className="truncate text-muted-foreground">{t("nav.workspace")}</span>
              {active && <><ChevronRight aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" /><span className="truncate font-medium">{t(active.labelKey)}</span></>}
            </div>
          )}
          <div className="flex min-w-0 items-center gap-2 lg:hidden">
            <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
              <SheetTrigger asChild>
                <Button type="button" size="icon" variant="ghost" aria-label={t("nav.openMenu")}><Menu /></Button>
              </SheetTrigger>
              <SheetContent side="left" aria-describedby={undefined} className="w-[min(90vw,20rem)] gap-1 overflow-y-auto pb-5">
                <SheetHeader><SheetTitle className="flex items-center gap-2"><MetisLogo size={22} />Metis</SheetTitle></SheetHeader>
                <div className="space-y-3 px-3">
                  {breakGlassSession && (
                    <p data-testid="emergency-session-pill-mobile" className="flex gap-2 rounded-lg bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-300">
                      <ShieldAlert className="size-4 shrink-0" />{t("nav.emergencySession.label")}
                    </p>
                  )}
                  <WorkspaceNav mode="mobile" resetBadge={badge} onNavigate={() => setMobileOpen(false)} />
                  <div className="space-y-1 border-t pt-2">
                    <Button type="button" variant="ghost" className="w-full justify-start" onClick={togglePrivacy}><PrivacyIcon />{privacyLabel}</Button>
                    {showAdminLogin && <Button type="button" variant="ghost" className="h-auto w-full justify-start whitespace-normal" onClick={() => { setMobileOpen(false); onAdminLogin?.(); }}><LogIn />{t("nav.adminSignIn")}</Button>}
                    {showLogout && <Button type="button" variant="ghost" className="w-full justify-start" onClick={() => { setMobileOpen(false); onLogout(); }}><LogOut />{t("common.logout")}</Button>}
                  </div>
                  <div className="border-t pt-2"><LanguageToggleMobile /></div>
                </div>
              </SheetContent>
            </Sheet>
            <Link to="/dashboard" aria-label={t("nav.home")} className="inline-flex items-center gap-2 rounded-lg font-semibold outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <MetisLogo size={23} className="text-teal-700 dark:text-teal-300" />Metis
            </Link>
          </div>
          <div className="flex min-w-0 items-center justify-end gap-1">
            <Button type="button" size="icon-sm" variant="ghost" className="hidden text-muted-foreground lg:inline-flex" title={switchLabel} aria-label={switchLabel} onClick={() => changeMode(top ? "sidebar" : "top")}>
              {top ? <PanelLeft /> : <PanelTop />}
            </Button>
            <LanguageToggle />
            <Button type="button" size="icon-sm" variant="ghost" onClick={togglePrivacy} aria-label={privacyLabel} title={privacyLabel} className="hidden text-muted-foreground sm:inline-flex">
              <PrivacyIcon aria-hidden="true" />
            </Button>
            {breakGlassSession && (
              <span data-testid="emergency-session-pill" title={t("nav.emergencySession.description")} className="inline-flex min-w-0 items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[11px] font-medium text-amber-800 dark:text-amber-300">
                <ShieldAlert className="size-3 shrink-0" aria-hidden="true" /><span className="truncate">{t("nav.emergencySession.label")}</span>
              </span>
            )}
            {showAccountMenu && <AccountMenu />}
            {showLogout && !showAccountMenu && (
              <Button type="button" size="sm" variant="ghost" onClick={onLogout} className="hidden gap-1.5 rounded-lg text-xs text-muted-foreground sm:inline-flex">
                <LogOut aria-hidden="true" />{t("common.logout")}
              </Button>
            )}
            {showAdminLogin && (
              <Button type="button" size="sm" variant="outline" onClick={onAdminLogin} className="hidden gap-1.5 rounded-lg text-xs sm:inline-flex">
                <LogIn aria-hidden="true" />{t("nav.adminSignIn")}
              </Button>
            )}
          </div>
        </div>
      </header>
    </>
  );
}
