# Design

## Context

The dashboard OIDC provider authenticates local operators, while the Gemini project adapter consumes scoped provider grants. Connecting those trust domains by email or reusing the dashboard client would give a dashboard login an unintended second purpose.

## Goals / Non-Goals

Prove control of the Google identity for one internal Gemini flow. Public callbacks, linking existing provider rows, token rotation, project billing decisions and live model use remain separate work.

## Decisions

- Use an explicit deployment-owned Google web client, a fixed callback path and Google's published endpoints. Never package third-party client credentials. Use the existing PKCE helper and OIDC verifier. Ask for the documented Gemini discovery scope and basic identity, without general Cloud access.
- Keep a small, expiring in-memory collection per client. Hash session bindings, state and nonce. Consume the matching state synchronously before the first await. Use the stored project and expected subject. A lost process or interrupted exchange requires fresh consent.
- Use the existing Gemini transport's route controls and bounded JSON reader. No ambient proxy, cookies, redirect, token retry or user-specified issuer. Only a strictly verified Google subject identifies the owner. Check the signed access token hash as well as the nonce. Keep the candidate private and outside the database until an independent decision on linking.

## Risks / Trade-offs

- A Google client in testing may be limited to assigned users. The release still needs an approved deployment client and live acceptance. Verify models and costs independently: scope acceptance alone cannot establish generation rights.
- The in-memory store requires callback affinity. Until a protected controller handles session binding, callback privacy and deployment credentials, the integration remains internal.
