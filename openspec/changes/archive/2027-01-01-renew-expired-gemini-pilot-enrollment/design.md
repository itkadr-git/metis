# Design

## Context

The account summary can ask for another Google sign-in after the owner's grant expires. Add always requests creation and the owner collision guard correctly refuses it. Internal enrollment already serializes writes against an exact ServingOwner and its model inventory.

## Goals / Non-Goals

**Goals:** let the designated administrator explicitly renew one expired or reauthentication-required grant, with the same project and Google subject. Report the result and re-read persisted setup.

**Non-Goals:** automatic sign-in, refreshing a usable or paused account, replacing the project, creating a source or granting inference, billing or client access.

## Decisions

- Add an optional strict `allowReconnect` permission to the private permit, default false. Expose `canReconnect: true` inside `geminiSetup` only for eligible rows.
- POST `/reconnect/projects` with the selected account key and its observed `lastRefresh`. Bind the result to the administrator's session, project, approved subject and exact stored grant. Use a five-minute opaque reference and a separate `/reconnect/start` with explicit consent. Creation and renewal references are not interchangeable.
- Use the existing owner-verification flow, callback, poll and cancellation. Recheck the target before upstream exchanges and under the existing import lock before replacing the grant. Return `reconnected` with the selected native name; leave mapping management separate.
- Reuse the model picker and Google handoff. Refresh saved rows after polling, including uncertain responses. Never select by email or automatically submit another attempt.

## Risks / Trade-offs

Old discovery decisions are generation-bound. A successful renewal requires granting visibility again. A refusal, expiry or stale attempt leaves the prior row and inventory intact. The pilot is opt-in and private; the ordinary installation has no renewal route.
