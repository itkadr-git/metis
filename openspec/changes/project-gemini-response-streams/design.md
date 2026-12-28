# Design

## Context

The Gemini adapter accepts decoded generateContent objects. Stream chunks can contain partial text, a candidate finish reason, metadata only, or an error despite HTTP 200. The earlier implementation treated STOP as conclusive and emitted calls as soon as a part arrived.

## Goals / Non-Goals

**Goals:** Stream visible text promptly. Produce one consistent Responses terminal and usage observation for JSON and SSE. Only release complete callable output after the upstream finishes successfully. Reuse scoped tool history, cache measurement and the source failure contract.

**Non-Goals:** Google authorization, billing, provider discovery, new routes, tool execution, image translation and changing release isolation. The transport owns decoding, deadlines and resource cleanup.

## Decisions

- Use one projector for a single candidate. `feed` validates a whole decoded chunk and emits available text. `finish` is called on clean EOF. An explicit error terminates immediately and wins even after STOP. Only a usage trailer may follow a finish reason.
- Preserve part order internally and keep public text IDs stable through signed replay. Delay the first call and everything following it until final validation. Only a successful tool outcome may supply a staged history step for the caller to publish after settlement.
- Build numbered events with the existing SSE formatter and feed decoded events to the shared source usage parser. The buffered path uses the same terminal, raising a redacted forwarding error for failures. Bound retained bytes, fragments and events.

## Risks / Trade-offs

A delayed trailer adds latency to tool availability. Partial visible text may already have reached the caller before an upstream failure. A failed terminal must remain authoritative. Unsupported parts and ambiguous terminal states fail closed.
