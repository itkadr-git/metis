import {
  ChartNoAxesCombined, ChevronDown, ChevronRight, KeyRound, LayoutDashboard,
  Settings2, UsersRound, Workflow, type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { NavLink, useLocation } from "react-router-dom";

import { ADVANCED_NAV_ITEMS, CORE_NAV_ITEMS } from "@/components/layout/nav-items";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { hasPermission, useAuthStore } from "@/features/auth/hooks/use-auth";
import { cn } from "@/lib/utils";

export type NavigationMode = "sidebar" | "rail" | "top";
type Section = (typeof CORE_NAV_ITEMS)[number] | (typeof ADVANCED_NAV_ITEMS)[number];

const icons: Record<Section["to"], LucideIcon> = {
  "/dashboard": LayoutDashboard,
  "/reports": ChartNoAxesCombined,
  "/accounts": UsersRound,
  "/apis": KeyRound,
  "/settings": Settings2,
  "/automations": Workflow,
};

type Props = {
  mode: NavigationMode | "mobile";
  resetBadge: string | null;
  onNavigate?: () => void;
};

export function WorkspaceNav({ mode, resetBadge, onNavigate }: Props) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const permissions = useAuthStore((state) => state.permissions);
  const visible = (item: Section) => hasPermission(permissions, item.requires);
  const core = CORE_NAV_ITEMS.filter(visible);
  const advanced = ADVANCED_NAV_ITEMS.filter(visible);
  const advancedActive = advanced.some(({ to }) => pathname === to || pathname.startsWith(`${to}/`));
  const horizontal = mode === "top";
  const compact = mode === "rail";
  const mobile = mode === "mobile";
  const side = !horizontal && !mobile;
  const itemStyle = cn(
    "relative flex min-w-0 items-center rounded-lg font-medium outline-none transition-colors focus-visible:ring-2",
    horizontal ? "min-h-8 px-2.5 text-xs xl:px-3" : "min-h-10 gap-3 px-3 py-2 text-sm",
    compact && "justify-center px-0",
    side
      ? "text-slate-300 hover:bg-white/10 hover:text-white focus-visible:ring-teal-300 aria-[current=page]:bg-teal-300/15 aria-[current=page]:text-teal-100 data-[active=true]:bg-teal-300/15 data-[active=true]:text-teal-100"
      : "text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-ring aria-[current=page]:bg-primary/10 aria-[current=page]:text-primary data-[active=true]:bg-primary/10 data-[active=true]:text-primary",
  );
  const headingStyle = "px-3 pb-1 text-[10px] font-semibold tracking-[0.12em] uppercase";

  function link(item: Section) {
    const Icon = icons[item.to];
    const label = t(item.labelKey);
    return (
      <NavLink key={item.to} to={item.to} onClick={onNavigate} className={itemStyle} title={compact ? label : undefined}>
        {!horizontal && <Icon aria-hidden="true" className="size-[18px] shrink-0" />}
        <span className={compact ? "sr-only" : "min-w-0 [overflow-wrap:anywhere]"}>{label}</span>
        {item.to === "/accounts" && resetBadge && (
          <span
            className={cn(
              "rounded-full bg-teal-200 px-1.5 py-0.5 text-center text-[10px] font-bold leading-3 text-teal-950 tabular-nums",
              compact ? "absolute -top-1 -right-1" : horizontal ? "ml-1.5" : "ml-auto",
            )}
          >
            {resetBadge}
          </span>
        )}
      </NavLink>
    );
  }

  return (
    <nav aria-label={t("nav.navigation")} className={cn("flex", horizontal ? "items-center gap-0.5" : "flex-col gap-1")}>
      {side && !compact && <p className={cn(headingStyle, "text-slate-400")}>{t("nav.workspace")}</p>}
      {core.filter((item) => horizontal || item.to !== "/settings").map(link)}
      {!horizontal && (advanced.length > 0 || core.some((item) => item.to === "/settings")) && (
        <>
          <div className={cn("mx-2 my-3 border-t", side && "border-white/10")} />
          {!compact && <p className={cn(headingStyle, side ? "text-slate-400" : "text-muted-foreground")}>{t("nav.management")}</p>}
          {core.filter((item) => item.to === "/settings").map(link)}
        </>
      )}
      {advanced.length > 0 && (mobile ? (
        <>
          <p className={cn(headingStyle, "pt-3 text-muted-foreground")}>{t("nav.advanced")}</p>
          {advanced.map(link)}
        </>
      ) : (
        <DropdownMenu>
          <DropdownMenuTrigger
            data-active={advancedActive}
            title={compact ? t("nav.advanced") : undefined}
            className={cn(itemStyle, horizontal && "gap-1")}
          >
            {side && <Workflow aria-hidden="true" className="size-[18px] shrink-0" />}
            <span className={compact ? "sr-only" : undefined}>{t("nav.advanced")}</span>
            {horizontal && <ChevronDown aria-hidden="true" className="size-3" />}
            {mode === "sidebar" && <ChevronRight aria-hidden="true" className="ml-auto size-4" />}
          </DropdownMenuTrigger>
          <DropdownMenuContent side={horizontal ? "bottom" : "right"} align={horizontal ? "end" : "start"} sideOffset={10}>
            {advanced.map((item) => (
              <DropdownMenuItem key={item.to} asChild>
                <NavLink to={item.to} className="cursor-pointer">{t(item.labelKey)}</NavLink>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      ))}
    </nav>
  );
}
