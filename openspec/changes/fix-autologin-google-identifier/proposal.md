# Proposal

## Why

The OpenAI browser worker can mistake Google's federated sign-in identifier for a phone challenge, as recorded for autologin record 53.

## What Changes

- Recognize the Google identifier by exact host and path before generic input heuristics.
- Return once to the configured native OpenAI sign-in path; report a recurring Google redirect as a federated sign-in blocker.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `autologin-relogin`: Define bounded recovery from the Google identifier screen.

## Impact

OpenAI sign-in screen decisions and tests. The browser navigation allowlist and queue gates remain unchanged.
