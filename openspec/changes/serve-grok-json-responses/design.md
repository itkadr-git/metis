## Context

Grok is an SSE source. Client `stream` selects a response representation, not a different upstream. The generic subscription collector accepts queued/in-progress acknowledgements at EOF, exposes provider errors and has no bound on accumulated output items. Those semantics cannot establish successful Grok completion.

## Decisions

- Apply streaming eligibility to the Grok candidate, including the disabled-source probe. Reuse the owned stream opener, its mapping validation and the current-grant check. Attach the stream to the dispatch while collecting so disconnects and errors keep the upstream observations.
- Carry the public model separately from the wire request. Share terminal projection across both formats; preserve the provider's final output when present, otherwise restore indexed items in order. Bound retained item data and never concatenate deltas or the whole stream.
- Drain the adapter so its terminal verdict settles account health. Consume only a completed or incomplete response for JSON, using the public output normalizer. Preserve actual usage and timings from the stream holder. Close the iterator on early exits and let the existing dispatch latch own the reservation, transport release and request row.
- Keep failure messages fixed. Read token counts and timings from the observed provider event before redacting the failure frame. An upstream application error releases the lease; missing terminals cool the account transiently. A downstream disconnect while waiting for JSON is not a delivered delta.
- Serialize the shared public frame with strict JSON numbers and UTF-8 before settlement. An invalid provider value must not fail the downstream JSON encoder after the key has already been charged.

## Verification

Use both public HTTP paths, alternate transport settings and trailing slashes against an isolated store with a deterministic relay. Compare full terminal data, count relay opens and finishes, inspect reservations, health, admission and request rows. Run existing WebSocket guards and neighboring source dispatch regressions. Real-provider acceptance is a separate step.
