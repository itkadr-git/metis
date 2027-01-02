# Design

## Context

The image turn already pins the client, transport and final image reference, checks access, bounds the exchange and verifies a single raster. Its only way to read media is a required caller callback. The prepared web client already owns a streaming HTTPS session.

## Goals / Non-Goals

**Goals:** Use that session by default and fail closed on unsafe destinations, ambiguous transfers, incomplete data or changed access. Keep the explicit reader contract for callers that supply their own transport policy.

**Non-Goals:** Creating sessions, obtaining other image variants, public route activation, downloading driver code at runtime, or retrying failed turns.

## Decisions

- Use a structural contract for a prepared streaming session. Check compatibility before generation. Recheck the authorized client and session before reading each destination. Do not copy credentials, create another client or close the caller's session.
- Share one strict HTTPS location validator with final candidate selection. Disable transport redirects and retries. Allow at most five bounded text pointers to distinct URLs on the same origin. Treat an HTTP redirect as a failed transfer.
- Stream identity-encoded bytes with backpressure, reject ambiguous framing and check the declared and actual lengths. Feed only a complete binary response to the existing raster and settlement pipeline. Each response and iterator has a scoped lifetime within the existing idle, total and cleanup deadlines.

## Risks / Trade-offs

- A different CDN, an incompatible transport or a changed pointer format can reject a legitimate image. Fail closed rather than send session traffic to another origin. Keep independent media transport implementations explicit.
- HTTP success and MIME type alone do not prove image validity. Preserve the existing raster inspection before delivery, and test cancellation, incomplete transfers and subsequent session use separately.
