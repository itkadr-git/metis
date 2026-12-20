# Design

## Context

The dashboard snapshot already loads visible accounts via `AccountsRepository` and maps usage data with the Accounts summary builder. Existing donut aggregates describe sampled usage; the pool panel describes nominal capacity.

## Decisions

- Carry the summary inside the existing overview snapshot. Older persisted snapshots may omit it; serve null during that interval and hide the panel, so unavailable data does not appear as zero. There is no separate query or polling loop.
- Use persisted statuses for the active count and reuse the selector's reauthentication eligibility helpers for the routable count. Inspect stored access-token expiry only for reauthentication-required accounts and expose only counts. Runtime and request-specific filters still belong to the selector.
- Sum existing per-plan credit values by window; preserve monthly-only presentation and avoid combining overlapping limits into one number. For example, an active Plus and an active Free with no usage samples contribute 225 credits per 5h, 7,560 per 7d, and 1,134 per 30d.
- Use the existing subscription expiry metadata with an inclusive last day (UTC for the snapshot). Confirmed paid-to-Free transitions overwrite the current plan; the database does not retain previous plans. A Free account without a recorded expiry cannot reliably be classified as a subscription loss.
- Keep bilingual copy in the dashboard feature and use the application's selected locale for labels and number formatting, since the shared locale catalogs are outside the edit scope.

## Risks / Trade-offs

- The summary follows the existing snapshot refresh cadence, including UTC expiry rollover. Existing snapshot status remains visible.
- No database migration or backfill is required.
