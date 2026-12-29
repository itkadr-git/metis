# Design

## Context

The project resolver already owns the selected grant, key, observed inventory, mapping and bounded check index. A successful check alone cannot determine whether a new request has the price needed for an applicable USD limit. Generic source projection would also copy raw mapping metadata to the native catalog.

## Goals / Non-Goals

**Goals:** Derive per-operation states and a safe internal projection for Responses clients using the existing wire serializers. Expose concise operator explanations in Russian.

**Non-Goals:** Public registration, actual client acceptance, an image tool inside Responses, automatic probes, quota reservation on read and new pricing policy.

## Decisions

- Reuse the key's model-filter predicate and the admission rate checks. Apply the price requirement to an enabled operation before displaying any past proof. Preserve the authoritative request-time reservation check.
- Read each applicable probe once from the bounded index. A running check and an eligible unverified operation are different actions. Never cache client views or use them as a dispatch credential.
- Start with a public alias and an allowlist of capability fields. Use existing OpenAI-compatible and native serializers and their context resolution. Treat image output as independent of the text Responses channel. Keep the public source repository filter intact.

## Risks / Trade-offs

Discovery is a point-in-time capability view, not an assurance of capacity or an upstream response. The operator can see why a mapping was omitted from a Responses list. Expired evidence requires another explicit check. Reverting the projection requires no data migration.
