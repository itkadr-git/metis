# Design

## Context

The existing Responses adapters normalize native input, v1 input and chat-style v1 messages. System text is lifted to instructions, while native developer messages remain in input. The Gemini history store validates complete signed function batches and binds them to a grant, client, model, session and preceding history. Both delivery modes use the same normalized turn.

## Goals / Non-Goals

**Goals:** Prepare one immutable native body from that turn, preserve text and function declarations in order, and enforce tool choice at projection. Reject unrepresentable requests before transport.

**Non-Goals:** Provider registration, Google authentication, project selection, charging, image support or support for arbitrary provider-specific options. Client settings cannot select an upstream endpoint, account or billing mode.

## Decisions

- Translate the normalized request directly, before Codex-specific field stripping. Keep model and authorization in the caller's validated scope and stream selection in transport. Retain the encoded body only once; return detached JSON for consumers. Apply the existing history bound to the entire serialized request.
- Emit top-level instructions and the leading developer prefix as `systemInstruction`. Reject late instructions where the normalized request still exposes the position. Preserve distinct user and model text messages. Match a signed leading text item and its following function group as one history step, before accepting plain assistant text.
- Use one native `tools[].functionDeclarations` array and `parametersJsonSchema` for object schemas. Keep names and descriptions; use the declared name when description is omitted. Refuse strict enforcement and unsupported declarations rather than dropping constraints. `ANY` may select all or a single declared function. Apply selection to the current answer, allowing the next turn to change its choice while preserving its declarations.
- Forward only validated maximum output tokens, sampling values and stop sequences to generation configuration. Model-specific acceptance of sampling controls requires live verification.

## Risks / Trade-offs

The shared normalizers may already have merged instruction text or normalized schema fields. The adapter's input contract begins after that normalization. Unsupported histories and response formats receive local, content-free validation errors. The isolated build continues to gate dedicated provider routes.
