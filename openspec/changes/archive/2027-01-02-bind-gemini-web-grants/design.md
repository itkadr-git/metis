# Design

## Context

The web client exposes account availability and model selection. These do not identify a signed-in user. An imported label identifies the intended local profile. Neither is sufficient to determine the active account or the validity period of its session.

## Goals / Non-Goals

**Goals:** Separate the worker's trusted identity source from profile selection. Enforce client, transport, profile and subject ownership for each managed generation. Fail closed on revocation during admission and delivery.

**Non-Goals:** Acquiring browser credentials, live provider login, Gemini API authorization, persistent identity enrollment, external model serving or changes to the imported inventory.

## Decisions

- A required worker-local resolver looks up an immutable grant by client. The trusted sign-in owner supplies the same object for the lifetime of that grant. Profile selection supplies only its intended target. This keeps identity resolution independent of request parameters. The resolver is a local lookup, not a network call per output frame.
- At handoff compare client and transport by identity, require explicit verified email, normalize only the address with the existing profile convention and preserve the stable subject verbatim. Check the original expiry with both monotonic and wall time.
- Pin subject ownership for the registry lifetime, including after retirement. Recheck grant identity after asynchronous inventory and authorization work and at the existing output guards. Observed replacement or revocation invalidates the generation permanently. Reuse the existing sweep and shared close path.

## Risks / Trade-offs

- A source that rebuilds grant objects per read will cause safe retirement. The sign-in owner must retain the original binding and replace it only on a new authorization.
- In-memory subject pins reset on worker restart. The external source of verified session identity remains responsible for authentication and durable ownership. A driver reporting only availability cannot serve as that source.
