# Spec Delta

## ADDED Requirements

### Requirement: Gemini diagnostics recognize complete short appends

Within one explicit Gemini conversation, diagnostics SHALL record `overlap` when both histories fit in their windows and the entire previous history is the start of the new one under the same instructions. This rule MUST NOT accept a short partial match, infer a provider cache hit or change anonymous thread matching.

#### Scenario: An image question continues the conversation

- **WHEN** a caller supplies a single image message, appends an answer and a follow-up question, then appends another image
- **THEN** both full appends report `overlap` for JSON and SSE, with the original measured cache counts
- **AND** replacing the original image in a short transcript reports `reset` even when the remaining messages match

#### Scenario: Only a short tail matches

- **WHEN** fewer than four retained messages match the beginning of a longer window and either history is truncated or the match excludes earlier messages
- **THEN** that short match alone does not establish a continuation
- **AND** identical windows and longer verified sliding overlaps retain their existing interpretation
