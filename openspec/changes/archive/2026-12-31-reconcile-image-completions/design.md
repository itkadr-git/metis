# Design

## Context

The streaming path used the item ID or a fallback index as mutually exclusive keys. The collector replaced its staged results with any nonempty terminal array. A provider can omit the ID or the result field from one representation of the same output.

## Goals / Non-Goals

Give JSON and SSE one bounded reconciliation rule, retain prompt and result metadata, and settle usage once. Keep previews, transport ownership, admission, routing and native image dispatch separate.

## Decisions

- Keep at most 16 distinct provisional images and 64 MiB of encoded data per request. Match an explicit stable ID first, then an unambiguous output index when one representation lacks the ID. An absent index is not evidence that the first item owns slot zero. Preserve the existing indexed-then-unindexed order for collected JSON and arrival order for SSE.
- Merge an omitted result or omitted metadata only across matching items. An explicit null, invalid result, incompatible ID or contradictory file cannot promote a provisional file to success. Preserve failed or incomplete item errors through terminal confirmation. A malformed completion does not confirm earlier bytes.
- Keep consuming through the terminal for usage. Drain a successful completion for the request log. On failure return the first terminal error to the route, which closes the upstream in its settlement path. A lone end marker preserves any earlier item error. Reuse existing file validation and accounting. Treat identical bytes in separate identified slots as separate results. An ID cannot move between explicit positions.

## Risks / Trade-offs

A terminal list may contain text or reasoning alongside images. Its array positions count all output items. When identity evidence is incomplete, the adapter must avoid merging unrelated outputs. Resolve the entire terminal list before checking whether an unindexed item could also be a newly supplied terminal result. Distinct explicit IDs prove these are two different outputs. Budget checks apply to retained files after reconciliation, not the number of copies received.
