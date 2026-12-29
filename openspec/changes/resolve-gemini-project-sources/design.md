# Design

## Context

Grant snapshots already separate Google projects and the transport checks access repeatedly. The source passed by the caller has no project identity and its model and account are selected outside the adapter. One manually assembled mapping currently validates against two project owners. The public release gate excludes Gemini.

## Goals / Non-Goals

Provide a stored internal source and live project resolver, taking a trusted owner and explicit approval resolver. Leave enrollment, granting key permissions, public dispatch, settlement and the decision about API payment to their respective owners.

## Decisions

- Use a separate internal `gemini_api` kind with a deterministic project-specific source ID, a fixed API endpoint, no source credentials and Responses only. Keep the existing source and model tables. A legacy subscription row or a compatible alias is never adopted. Source IDs identify the project; they confer no access.
- Configure exact `gemini/<slug>` identifiers from the selected owner's current observed model IDs. Support explicit aliases and streaming, tool and vision options. Add missing mappings only on explicit configuration, preserving existing options, disabled rows, prices and aliases. Reject incompatible source identities or collisions atomically. No automatic client grants.
- Derive visible names and the request scope from the same access check. Load current stored key restrictions, the exact source, and the selected owner's model observation. Validate the selected project and API authorization, including before provider contact and at finalization. Use fresh sessions and avoid holding a database transaction while contacting a provider.
- Preserve the lower-level transport for synthetic tests. Use the same strict source binding at preparation and dispatch. Public registration, discovery and generic management keep the internal source isolated.

## Risks / Trade-offs

The project identifier is not stored in raw source metadata. The deterministic source ID is a lookup convention, not a secret. The resolver still checks the original grant and project on every use. The internal path takes an authenticated key identifier from the caller; it is not an authentication endpoint.
