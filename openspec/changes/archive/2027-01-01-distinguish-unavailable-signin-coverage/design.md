# Design

## Context

The overview is produced in the background for three timeframes. The account list supplies routing and reauthentication; the internal planner supplies additional sign-in and console counts. The previous fallback constructed an empty measurement in connector mode. Both response parsing layers also supplied zero for missing totals.

## Goals / Non-Goals

**Goals:** preserve independent pool facts, explain missing measurements, keep comparable legacy data and recover on the next generation.

**Non-Goals:** querying the live console on the HTTP path, changing the sign-in scheduler, modifying accounts, or invalidating the snapshot cache.

## Decisions

- Use an optional coverage discriminator on the existing pool payload. The collector supplies a real measurement or a bounded reason. Keep the existing count names and omit unmeasured fields; the earlier bundled client already treats them as optional. No database changes.
- Isolate failures at the sign-in read boundary. The planner still classifies an individual incomplete credential using its established rule. A failed read of the shared state differs from a valid empty registry. Only a fixed reason travels to the client.
- Validate the four mutually exclusive recovery groups against reauthentication and the three console totals separately. Preserve partial optional detail where it has a measured parent; keep the existing page-level freshness notice. Earlier all-zero payloads without a measurement signal are ambiguous, so prefer a notice to asserting zero alerts.

## Risks / Trade-offs

- A stale generation can still show its last measured values until refresh. Use the existing freshness indicator, never a request-time retry.
- Optional fields allow rolling upgrades. A cached older client can still display its own defaults until reloaded. Validate both the current packaged application and earlier response shapes.
