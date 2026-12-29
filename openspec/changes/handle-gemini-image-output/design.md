# Design

## Context

The internal Gemini adapter projects text and calls. Google documents image results as inline parts and edit input as text with an inline original. Thought images are internal intermediates, not an OpenAI Images preview contract. See https://ai.google.dev/gemini-api/docs/generate-content/image-generation.

## Goals / Non-Goals

Support one explicit generation or edit, delivering a final image through existing JSON and SSE Images translators. Keep public routes, masked edits, multi-turn image conversations, previews and activation outside this change.

## Decisions

- Keep opt-in flags in strict Gemini mapping metadata; old mappings default off. Reuse scoped expiring checks with a distinct key per operation. Use fixed synthetic prompts and a color-change check for edits. Never infer support from naming or model listing.
- Build a single user turn with IMAGE output. Accept only inline original pixels. Reuse grant checks, quota gates, existing image workers, usage projection and the dispatch owner. Disallow dollar-limited requests until separate image pricing is available. Do not assign text prices to image requests.
- Keep candidate and stream safety checks in the existing projector. Suppress private parts and buffer at most one visible file under wire and pixel limits. On a clean stopped attempt, account for reported usage even if local file validation fails. Only emit a verified result on the final Responses event; the existing Images translators produce one file or one error. Require measured usage when applicable, never retry a generation.

## Risks / Trade-offs

One synthetic result is evidence of the tested operation, not quality or permission to bill a different project. Explicit checks may consume API quota. Simulations prove local behavior only. Rollback by reverting code; mappings configured with output flags require removing those optional flags before downgrade.
