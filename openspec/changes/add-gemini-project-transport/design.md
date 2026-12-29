# Design

## Context

Input validation, a scoped immutable turn, the shared serving pool and the response projector already exist. Earlier adapter tests supplied their own HTTP layer. Dedicated Gemini sources are excluded from the current public build.

## Goals / Non-Goals

Connect these pieces over the documented Gemini API, using an explicit project approval boundary. Keep account onboarding, inventory synchronization, user-facing configuration, billing policy and public dispatch outside this change.

## Decisions

- Require a trusted caller to supply an approved API project and re-resolve the current access scope. Never infer approval from the Google identity, a configured subscription, the conversation or an API route. Require the exact owner and confirmed model through the existing exclusive provider pool. Check the original grant and access before lookup, before POST and before finalizing a successful result.
- Use the model resource with the OAuth bearer and quota project in headers. Pin the service and method instead of accepting a user-supplied base URL. A model lookup shows method availability, not payment source or a guarantee of inference rights. Treat actual generation denial separately. Use only a resolved endpoint or explicit direct egress, no cookies, redirects or generation retries.
- Bind the delivery mode into the prepared turn. Consume bounded JSON or framed SSE into one projector, including failures after STOP. Expose a context-managed exchange so cleanup works before iteration and on cancellation. The caller owns billing settlement, health decisions and signed-step publication; this layer only releases its exclusive claim.

## Risks / Trade-offs

- A catalog request per turn adds latency. Keep the lookup bounded and avoid a cross-project permission cache.
- A transport failure can occur after partial text. Use a single failed terminal without resubmission. Never forward provider diagnostics.
- Local HTTP checks cannot establish an operator's payment authority or confirm live inference. Require separate approval and live acceptance before exposure.

## Migration Plan

Internal adapter only, with no public wiring or database change. Revert the change as a unit if required.
