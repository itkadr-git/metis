# Design

## Context

Bridge lookup inspects cached availability before a potentially long admission wait. A live socket can retain an active ORM snapshot after a successful pause. Both `/v1/responses` and `/backend-api/codex/responses` reproduced a second send on A even with B available.

## Goals / Non-Goals

Reject unsent work on a blocked destination, preserve context and existing requests, and reuse existing admission and accounting cleanup. Selection, billing policies, and direct WebSocket behavior are outside this change.

## Decisions

Use the routing cache at the shared send boundary, after context dispatch and before attempt accounting. Identify local refusal separately from transport failure: retiring a healthy socket would interrupt unrelated work. Use the existing previous-owner and preferred-account errors. A local refusal on a retry describes only that attempted resend. Keep earlier upstream outcomes with their existing settlement owner.

## Risks / Trade-offs

A delayed cache update is subject to the existing replication bound. Test a real admission wait using the session semaphore, a successful API pause, persisted state, and a synthetic upstream. Check both route families, reservations, final preflight and reactivation.
