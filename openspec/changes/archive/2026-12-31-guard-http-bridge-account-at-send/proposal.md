# Proposal

## Why

A Responses request can pass HTTP bridge lookup, wait for a busy connection, and then use an account that the operator has already paused. Both public HTTP route families reproduced the race on a warm upstream.

## What Changes

Check routing availability again before handing a frame to the HTTP bridge upstream. Refuse an unavailable destination locally, unwind only the unsent work, and preserve the ability to resume a conversation. Cover the race through the public account and Responses APIs.

## Capabilities

### New Capabilities

### Modified Capabilities

- `account-routing`: enforce a routing block that takes effect after a bridge lookup and before a send.

## Impact

HTTP Responses bridge submission, prewarm and retry send paths, routing operations guide and regression coverage. Uses the existing routing cache, reservation lifecycle and public errors.
