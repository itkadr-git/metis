# Tasks

## 1. Owner verification

- [x] 1.1 Cover the internal entry point with signed synthetic Google responses, session binding, expiry, replay, invalid grants, denial and privacy checks. Confirm the missing interface on the base revision.
- [x] 1.2 Implement one-time Google consent and owner verification. Check the code exchange and key lookup on a local HTTP stub, including concurrent callbacks and interrupted exchange.
- [x] 1.3 Sync the account provider requirements and context, including the boundary between identity and project approval. Check the documented endpoints and requirements.

## 2. Integration

- [x] 2.1 Verify OIDC, Gemini transport, catalog and public release boundaries, lint, types and strict OpenSpec.

## Workflow follow-up

- Exercise the packaged module with a locally signed response in an isolated container built from the committed revision before publication.
