# Design

## Context

The pilot already checks the administrator, project, enrollment generation, client policy and price requirements in the private catalog API. Its normal source assignment route would change the scope of the whole key.

## Goals / Non-Goals

**Goals:** let the authorized operator review a single prepared model, confirm temporary visibility and explicitly withdraw the key's pilot access from the dashboard.

**Non-Goals:** changing ordinary API key scopes, enabling inference, granting spending authority, importing browser profiles or exposing the pilot publicly.

## Decisions

- Mount a localized dialog from the existing setup summary. Scope its lifetime to the current operator and enrollment. Load key metadata only on opening and require explicit selection.
- Keep the one-use reference in component memory. Compare the preview to the displayed setup, enforce a conservative local review deadline and let the server make the final access decision.
- Use the existing no-store administrative requests. Offer separate confirmation for key-wide withdrawal even after a lost reply. Point to private discovery for verification from the client.

## Risks / Trade-offs

- A grant can lapse early on session expiry, policy changes or restart. Show the confirmation as an outcome rather than a live availability claim. Reopening does not assume an active grant.
- Closing an in-flight write cannot undo a server commit. Prevent automatic retries and disclose uncertain outcomes. Server-side review is authoritative for key rotation and project changes.
