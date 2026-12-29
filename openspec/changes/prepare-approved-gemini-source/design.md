# Design

## Context

Enrollment observes more models than the operator selected. A key assignment refers to an entire source. Trusted bulk setup of an assigned source can therefore publish a newly enabled mapping to existing clients.

## Goals / Non-Goals

Give the private pilot a separate, revocable local setup step with an observable result. Preserve the enrollment response and existing trusted bulk operation. Client access, paid use, public serving, dashboard controls and live acceptance are separate work.

## Decisions

- Retain only the latest verified owner generation, chosen project and model, operator binding and attempt reference in a bounded worker-local offer. Expire it after five minutes, on a fresh sign-in or at shutdown. A preview uses the existing flow reference in the request body. A new reference for confirmation avoids replaying a login claim as consent.
- Consume the current reference before asynchronous work. During setup, reject concurrent previews. Allow a fresh preview after a failed attempt while the offer and its policy are still valid. No provider credentials or Google callback data need to be retained.
- Use the existing project source transaction with one exact mapping. Under its source lock, reject a new mapping when any assignment exists. Relying on key allowlists alone would miss unrestricted keys and future policy changes. Recheck the stored operator and grant and consult the local project policy after flush. Check positive access snapshots after their read session closes.
- Return fixed errors and a separate success audit. Exclude the routes from ordinary assembly and keep the generic management surface closed.

## Risks / Trade-offs

- A worker restart loses pending confirmations. The verified account persists. The administrator must review it separately rather than retry enrollment blindly.
- Independent permit and database stores have no atomic cross-store transaction. Use a final local policy check immediately before commit and validate again for later reads. The pilot never issues spending authority.
