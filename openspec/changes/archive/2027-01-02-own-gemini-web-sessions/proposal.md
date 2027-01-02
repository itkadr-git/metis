# Proposal

## Why

A text conversation protects its own turn, but an image request and another conversation can concurrently open chats on the same prepared Gemini Web client. Metis needs one owner for each active local profile across both paths.

## What Changes

- Bind a prepared client and its transport to one imported organization, profile, identity and authorized generation for a bounded lifetime.
- Share a per-profile admission check between text and image delivery. Preserve independent confirmed positions for separate text callers.
- Refuse stale bindings, duplicate ownership and overlapping turns. Drain active work on retirement and close the client once.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: define the local session owner and constraints for managed Gemini Web turns.

## Impact

Internal Gemini Web request orchestration, read-only inventory lookup and integration tests. No new public routes, model listings, account state changes or external dependencies.
