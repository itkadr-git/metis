# Design

## Context

`sync_gemini_catalog` already classifies Google API errors. Both grant and project denials retire model evidence. The setup projection tests the missing confirmation first and loses the reason. A rejected, unexpired credential also leaves the pilot without its existing renewal path.

## Goals / Non-Goals

Expose a precise recovery action on the saved row. Preserve normal source setup, temporary client decisions and permit boundaries. Keep OAuth enrollment, generation, spending and the ordinary server separate.

## Decisions

- Publish a confirmed grant rejection as a guarded `reauth_required` account transition in the same transaction as the catalog result. A second unguarded write could affect a newer attempt. Project access failures retire the observation only. A local validation error is not a Google verdict.
- Read a current catalog refusal before falling back to missing inventory. Prefer explicit lifecycle restrictions and discard obsolete evidence. Use the existing localized enrollment messages. Preserve the existing renewal checks, including explicit permission, exact target and consent.
- Existing inventory and the client list depend on the same confirmation. Test both against actual HTTP responses from a local catalog, including an error in a successful HTTP envelope. A new complete project refresh can recover the same mapping.

## Risks / Trade-offs

- A delayed refusal could override a newer observation. Check the pending attempt and current owner grant before publication; cover a concurrent success and a manual pause.
- An older dashboard can ignore an unknown setup status. Package the UI with the API. No new fields in the database; a rollback uses the matching pre-upgrade store.
