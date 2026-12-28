# Design

## Context

The existing source calculator accepts a completeness flag and an unknown cache count. The reservation path intentionally has different defaults. Only Grok currently preserves a nullable source total through storage, mapping and formatting.

## Goals / Non-Goals

Price Cursor attempts using measured categories and rates captured at dispatch. Keep key accounting, Codex pricing, aggregate totals and upstream responses independent. No billing calls, tariff guesses or schema migration.

## Decisions

- Share one subscription-kind gate across dispatch, persistence and history. Only the log path requests complete rates. Use the existing cache reporting bit to distinguish omitted cache counts from reported zero. Incomplete output measurements must not be priced as zero output.
- Store the result directly in the nullable cost column. Return only that historical total for these sources, avoiding rounding and the generic OpenAI breakdown. Share the existing localized subscription display for rows and details.
- Avoid rewriting historical rows: a zero with no measured usage is ambiguous and displayed as unknown. Earlier Cursor rows with measured usage may contain either an explicit zero or a placeholder; current prices cannot disambiguate them.

## Risks / Trade-offs

- Applying strictness to the settlement path could change limits → test reservation and key balances alongside history.
- Repricing by model name corrupts historical amounts → test a name that also has native pricing, tariff edits and backfill.

## Migration Plan

Use existing nullable columns. Release with the approved 1.31 package. A branch revert restores the old behavior for subsequent requests; no data backfill is required.
