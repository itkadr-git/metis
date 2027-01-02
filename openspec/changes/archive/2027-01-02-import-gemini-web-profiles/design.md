## Context

The existing read-only review validates the published Google AI registry. A web profile number and email are useful for migration but do not constitute a grant. The existing provider account store requires credentials and is considered by request routing.

## Goals / Non-Goals

- Retain the source number and normalized email after a single metadata import. Support conflicts, repeat runs and source retirement.
- Keep web identity separate from API accounts, credentials, lifecycle and quota. Session verification and request execution are separate work.

## Decisions

- Use a dedicated `gemini_web_profiles` table in the configured Metis database instead of dummy grants or an ongoing file mount. The source organization UUID, original number and normalized address describe an immutable assignment. Limit the installation to one web organization and 1,000 web profiles. Serialize writers before checking conflicts, including the first import.
- Explicitly match the organization, require a preview fingerprint for writes and reject inconsistent batches in full. Retain the existing bounded CLI parser. Output numbers and counts only; store an aggregate audit row in the same transaction as inserts.
- Give the signed-in preset administrator a dedicated, uncached GET projection. A web profile has no effect on provider routing or subscription counts. There is no dependency on the old service after import.

## Risks / Trade-offs

- Reassigned numbers or addresses could merge unrelated owners → refuse all changes and identify the conflicting profile numbers. Preserve case-normalized aliases including plus signs and dots.
- The metadata is private → keep addresses out of CLI output, errors, audit details and public models. Only the local inventory view includes them.

## Migration Plan

Upgrade through Alembic, preview and confirm explicitly. Inspect the local inventory after removing the input. Verify the empty-table downgrade before rollout. Refuse downgrade with imported profiles to prevent silent loss. Whole-store recovery preserves the table; the existing account JSON export has separate scope.
