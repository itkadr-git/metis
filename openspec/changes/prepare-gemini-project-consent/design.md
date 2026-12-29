# Design

## Context

The accounts page already owns an add dialog and a provider list. Historic identities are useful for filtering but do not describe the server's executable connectors. The existing Google owner flow and transactional Gemini enrollment are internal.

## Goals / Non-Goals

Exercise one new Gemini API account through the same assets and application factory used for a release. Keep the pilot an explicit server composition with an operator-provided policy and OAuth client. The default application has neither a project list nor a dedicated router. Project administration, reconnect, automatic profile migration, model generation and client assignments are separate.

## Decisions

- Advertise a boolean on the existing protected list. Fetch short-lived choices only after selecting Gemini. Use a display label, opaque reference, bounded native model list and declared API billing mode. Only an authenticated preset administrator with write access may use the flow.
- Require affirmative consent to the catalog check for the specific model. Send just the reference, model and confirmation. Validate the Google destination and preserve a separate, short-lived, session-bound attempt. The original form checks for the result after Google returns in a separate tab.
- Keep exchange and enrollment on a protected POST. The callback only deposits a matching authorization response. Strip the query from the server-owned request scope before logging. Use fixed localized messages. Reuse the existing owner verification, project approval and atomic persistence boundaries. Keep pending attempts bounded and clear them on cancellation, completion or expiry.

## Risks / Trade-offs

- The running worker owns attempts. A restart needs fresh consent. Expired, revoked and ambiguous choices fail closed. Proxy logging policy and callback affinity must be reviewed before live activation.
- Project labels and declared API billing are supplied by the approved deployment policy. The catalog check does not attest to price, remaining quota or successful generation.
