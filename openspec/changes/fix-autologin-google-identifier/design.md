# Design

## Context

The generic form classifier can interpret the identifier field's email-or-phone label as a dedicated phone check. The OpenAI worker already uses an allowlisted native login URL for stalled ChatGPT entry.

## Goals / Non-Goals

Distinguish the confirmed federated entry route and recover to native OpenAI sign-in. Google authentication automation and additions to the browser allowlist are out of scope.

## Decisions

Use the exact hostname and path, before generic form heuristics. Record a single native recovery in the flow for the whole attempt, including normal server-error recovery. On recurrence, expose a dedicated help step. Treating the identifier as an ordinary email field would submit a credential to a different provider.

## Risks / Trade-offs

A federated-only account may redirect again; operator-assisted provider sign-in is then required. Other Google sign-in routes are outside this narrow change.
