## 1. Domain module

- [x] 1.1 Add typed provider descriptors: OpenAI Codex plus Grok, Cursor,
  Gemini, Antigravity, GitHub Copilot as separate providers with identity
  families, capability sets and activation programs.
- [x] 1.2 Add the account lifecycle state machine and the per-program
  activation state machine as frozen transition graphs with pure transitions.
- [x] 1.3 Add immutable per-provider account snapshots carrying activations,
  with no-secret models and opaque account keys.
- [x] 1.4 Add the immutable registry (lookup by enum or string, identity-family
  queries, duplicate rejection) and the safe error family.

## 2. Tests

- [x] 2.1 Cover provider isolation: transitions never mutate other providers'
  snapshots and the same account key stays two states on two providers.
- [x] 2.2 Cover the Google split: an Antigravity ban leaves Gemini on the same
  Google account active, and the Antigravity promo never reaches Gemini.
- [x] 2.3 Cover activation independence, undefined moves, registry lookup and
  immutability, safe error payloads, and the secret-field denylist.

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, the new unit suite, and strict
  OpenSpec validation for the change and the specs tree.

## 4. Integration (future, separate changes)

- [ ] 4.1 First consumer integration: wire a provider's accounts, persistence
  and routing through this framework and refine that provider's descriptor.
