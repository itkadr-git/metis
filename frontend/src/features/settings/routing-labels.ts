import type { DashboardSettings } from "@/features/settings/schemas";

export type RoutingStrategy = DashboardSettings["routingStrategy"];

export const ROUTING_STRATEGY_LABEL_KEYS: Record<RoutingStrategy, string> = {
  usage_weighted: "settings.routing.strategy.usageWeighted",
  round_robin: "settings.routing.strategy.roundRobin",
  capacity_weighted: "settings.routing.strategy.capacityWeighted",
  weekly_first: "settings.routing.strategy.weeklyFirst",
  relative_availability: "settings.routing.strategy.relativeAvailability",
  fill_first: "settings.routing.strategy.fillFirst",
  single_account: "settings.routing.strategy.singleAccount",
  sequential_drain: "settings.routing.strategy.sequentialDrain",
  reset_drain: "settings.routing.strategy.resetDrain",
};
