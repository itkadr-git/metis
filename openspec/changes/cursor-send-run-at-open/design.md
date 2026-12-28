# Design

## Context

The native `http2_bidi_v1` helper can stream an initial request body before it receives response headers and keep the upload open. The Python open operation returns after the headers. Existing HTTP tests substitute the open call, and the standalone native probe sends arbitrary bytes instead of a Cursor request.

## Goals / Non-Goals

- Support a peer that waits for Run before replying and a peer that replies to the request headers immediately.
- Keep one Run per request, scoped to one current key, account, model, route and turn. Preserve subsequent context and KV traffic, bounded cleanup, health settlement and usage.
- Keep the existing native protocol, deadlines, cancellation and credential handling. Do not retry a possibly dispatched Run.

## Decisions

- Reuse the initial body field. Frame the validated request with its owned conversation ID and claim the generation before the opener can transmit it. Hand the claim to the runner on successful open. A standalone runner on an already-open empty stream continues to claim and send on first consumption.
- Check the selected grant before discovery and recheck it and the active claim after the remote endpoint lookup, immediately before submitting the body to the native client.
- A failed or cancelled open must relinquish its own claim, including when a peer refuses a request. A claim belongs to the stream after handoff, even if the body is never read.
- Exercise the HTTP route through the packaged worker against an isolated TLS peer. Verify the Run and the context reply as separate frames, including a fragmented response and a request that spans multiple HTTP/2 DATA frames.

## Risks / Trade-offs

- Sending a second Run after headers would duplicate work. Verify the observed order on the wire and the reservation count.
- The peer may have accepted work before its headers arrive. Preserve transport cancellation, never replay on timeout, and verify that a later request acquires an independent turn.
