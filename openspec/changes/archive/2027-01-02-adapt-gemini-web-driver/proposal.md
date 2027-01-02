# Proposal

## Why

The web text exchange consumes cumulative visible text with frozen turn identifiers. The candidate driver supplies mutable replies, an approximate model resolver and separate raw text deltas. Directly forwarding those fields could advance the wrong conversation or expose a different answer.

## What Changes

- Connect a caller-owned web client to the internal text exchange through a typed adapter.
- Check exact model availability, isolate each attempt and validate the chosen reply and final chat position.
- Exercise success, interrupted streams and retry using synthetic conversations and the selected library's public chat interface.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: specify the contract for adapting Gemini Web driver results.

## Impact

Internal Gemini Web exchange and tests. The client owner supplies a prepared session. Packaging, model activation, login and client routes remain separate decisions.
