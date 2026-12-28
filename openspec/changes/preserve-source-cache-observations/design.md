# Design

## Context

`SourceUsage` contains both the normalized count used by key settlement and a flag for actual observations. The existing report predicate handles explicit observations and treats older source rows with a zero or an input-sized cached count conservatively. Chat lacks the flag and both compatible log paths omit it.

## Goals / Non-Goals

**Goals:** Make new compatible rows unambiguous. Define a transport-independent Gemini usage projection that can travel through the same parser. Preserve report weighting across retention.

**Non-Goals:** Changing prices, inference routing, sticky sessions, provider credentials, release scope, historic reports or the database schema.

## Decisions

- Normalize Chat and Responses counters at a common boundary. Keep the integer used for settlement separate from the nullable observation used by log writers. Never deduce presence from a nonzero normalized count.
- Emit only valid cache observations when projecting Gemini metadata. Require prompt and candidate counts, validate optional tool and thought counts, and check any supplied total against their sum. The original prompt bounds the cached part. Feed the resulting Responses usage through the existing JSON and SSE parsers; use snapshot replacement, not addition or a second accumulator. Keep the translation independent of provider credentials and endpoint discovery.
- Retain the report predicate rather than reclassifying old zeros. Test key reservations and filtered raw and rolled-up data at the public endpoints.

## Risks / Trade-offs

Historic endpoint values remain ambiguous. A shared log writer also handles token-only sources: total-only usage supplies no cache measurement. An offline projection cannot establish provider access or live cache behavior. Keep the connector gated for separate acceptance.
