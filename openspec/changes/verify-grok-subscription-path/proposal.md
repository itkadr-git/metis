## Why

A device login, an independently seeded source and a request that supplies tools unconditionally can all pass in isolation. That does not exercise a client discovering the new source's tool capabilities, consuming it with the assigned key and accounting for the result.

## What Changes

- Exercise a complete device grant, discovery, assignment, Responses and usage sequence against one store with external provider URLs pointing at a loopback fixture.
- Carry an explicit provider declaration of parallel function support to the newly provisioned model's client entry. Keep operator settings authoritative.

## Capabilities

### Modified Capabilities
- `grok-model-source`: provision tool capability from explicit evidence, preserve reviewed settings and verify the full operator-to-client path.

## Impact

Managed Grok discovery, key-scoped model catalogs and integration coverage. Live subscription acceptance is a separate operator check.
