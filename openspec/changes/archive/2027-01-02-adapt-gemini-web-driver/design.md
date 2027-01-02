# Design

## Context

The web client can resolve approximate names, reassign mutable metadata after a stream drains, and supply both decoded text and a raw delta. A web profile in the inventory has no serving authority. The owner of a prepared client is responsible for current profile and client access.

## Goals / Non-Goals

- Attach a caller-owned client to a single authorized conversation and adapt its visible text to the existing Responses exchange.
- Keep provider login, HTTP routing, enrollment, media delivery and dependency distribution outside this boundary.

## Decisions

- Use structural interfaces for the prepared client, chat and result. The application does not load a driver from the environment. The client owner binds the profile, generation, session, model and client scope once, and supplies a current authorization check.
- Match an exact available model identifier in the client's own inventory. Check the resolved identifier because names may have aliases. Make a fresh chat for each attempt, passing only that identifier and the immutable last confirmed position.
- Copy the visible text and identifiers out of each result. Keep the driver's unknown or running state nonterminal. Require the exact finished state and verify that the chat's final position and output still agree after exhaustion. A truncated, ambiguous or nontext result cannot move the conversation.
- Use the existing exchange for timeouts, final authorization, delivery and rollback. Give it a closeable iterator owning at most one read. Waiting through a proxy lets a read timeout enter the separate cleanup budget even when the driver is waiting in its finalizer. Close the per-turn stream on every exit. The prepared client belongs to its caller.

## Risks / Trade-offs

- The adapter intentionally rejects ambiguous results even if they contain plausible text. A rejected attempt can be retried from the previous confirmed position.
- A synthetic driver transport can verify library interoperability and errors, but only separate provider acceptance can verify a live session.
