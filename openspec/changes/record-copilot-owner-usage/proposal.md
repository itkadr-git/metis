# Proposal

## Why

Copilot sessions persist turn count and timestamps, but not the user's actual token and premium-request consumption. Re-adding cumulative SDK totals would double-count resumed sessions, while a metrics outage must not cause a duplicate model turn.

## What Changes

- Read `session.usage.getMetrics` after each assistant turn and store its cumulative snapshot on the owned session.
- Add nullable token, cache, premium-request and nano-AIU fields through a linear additive migration.
- Add an owner-scoped usage endpoint with per-session facts and aggregate known totals.
- Preserve prior metrics and return a safe usage warning without repeating the prompt when metrics cannot be read.

## Capabilities

### Modified Capabilities

- `copilot-session-v1`: durable user usage and metrics-failure behavior.
- `database-migrations`: additive Copilot session usage columns.

## Impact

Copilot session model, migration, manager, API, fake-SDK tests and documentation. Quota readings remain admission data, nano-AIU and premium multipliers are not presented as currency, and no credential or prompt content enters usage responses.
