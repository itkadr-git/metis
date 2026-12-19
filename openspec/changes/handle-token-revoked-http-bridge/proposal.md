## Why

OpenAI can reject a pre-created HTTP bridge request with HTTP 401 and code `token_revoked`. The bridge auth classifier omits this code, so the existing auth replay, account quarantine, and failover path never starts and every new request can select the same dead account.

## What Changes

- Classify `token_revoked` as an upstream authentication failure.
- Reuse the existing bounded auth replay and permanent-failure handling.
- Verify that a repeated revoked account is excluded and another eligible account can complete the request.
