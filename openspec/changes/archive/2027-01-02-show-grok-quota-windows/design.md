# Design

## Context

The provider returns a weekly utilization percentage and a monthly amount and limit. Model sync stores one merged snapshot. After alternating weekly and monthly failures the retained values are correct but the single observation time moves forward. Period ends can be dates or timestamps, and neither response explicitly promises a reset.

## Goals / Non-Goals

**Goals:** Present usage and remaining quota together, distinguish saved observations from a new measurement, and make the last confirmed plan change visible on the operator dashboard and account row.

**Non-Goals:** Estimating reset times, price or serving eligibility, changing model selection, adding provider traffic or changing database schema.

## Decisions

- Store observation metadata with the existing normalized JSON under the existing attempt guard. Derive a successful window's time from the row timestamp and preserve a failed window's last confirmation independently. A legacy failed window has no known time. Preserve the previous known plan through a failed monthly read and clear the transition on the next successful monthly read.
- Keep the last good snapshot intact on total failure. Compare the stored grant and catalog success time to mark an older observation without changing the saved values.
- Read a bounded set of the latest Grok snapshots once per dashboard generation. Share the restricted operator gate for model coverage, return only short local references and quota fields, and link to Accounts for the full list and catalog review.
- Reuse the same display in both locations, derive remaining percentages in the UI and show only validated dates or zoned timestamps. Date-only boundaries do not imply midnight.

## Risks / Trade-offs

The operator overview is a sample of the latest observations. A count and link make its scope explicit. A broken or missing observation cannot be treated as zero quota. Rollback uses the release's matching pre-upgrade store.
