# Proposal

## Why

Copilot sessions check access before an operation, but their token callback retains one account snapshot. A later revocation or token rotation can therefore leave the callback stale, and no user-specific quota decision prevents paid overage before model work.

## What Changes

- Reload ownership, lifecycle, expiry and the current encrypted token on every session token-provider invocation.
- Call `account.getQuota` with the current user's GitHub token before creating or resuming model work.
- Refuse finite exhausted premium-interactions quota and every provider-enabled overage; distinguish unavailable quota from exhaustion.
- Prove that revoking A does not interrupt B and that a fresh reauthentication uses the new token rather than cached access.

## Capabilities

### Modified Capabilities

- `copilot-session-v1`: fresh grant callbacks and user-specific quota admission.

## Impact

Copilot session manager, fake-SDK integration regressions and operator documentation. No schema, shared token, model pooling, BYOK or paid-overage change.
