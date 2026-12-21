## Why

Cursor API-key onboarding persists only the exchanged short-lived access token. A stored account therefore cannot exchange the original user API key again after that token expires, which makes sustained subscription serving impossible.

## What Changes

- Persist the operator-supplied Cursor user API key as the encrypted refresh credential while continuing to store the exchanged access token separately.
- Document that the exchange itself mints no refresh token: the stored refresh credential is the durable user API key used for a later exchange.
- Keep historical records readable. Records without the durable credential require a fresh API-key onboarding before another exchange; no plaintext backfill or migration is possible.

## Capabilities

### Modified Capabilities

- `account-providers`: Cursor API-key onboarding preserves a durable exchange credential without exposing it.
