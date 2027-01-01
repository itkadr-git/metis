# Design

## Context

The launcher checked the administrator's role and password but the local dashboard also checks its sign-in policy. With two administrators and emergency-only access the old launcher accepted the wrong operator even though the login service refused that account.

## Goals / Non-Goals

**Goals:** align both private launch paths with local operator eligibility and separate installation failures from provider decisions.

**Non-Goals:** enabling Gemini on the ordinary server, changing authentication, proving that a person controls a factor, testing a provider or approving charges.

## Decisions

- Preserve the database-independent permit check. Reuse the same deployment, storage, policy and final permit checks for preflight and serve. Never persist or reuse readiness.
- Query one named operator and the singleton policy through read-only SQLite. Select presence flags for sensitive fields. Apply the existing emergency qualification predicate to the named administrator, rather than counting eligible users across the installation.
- Separate the fixed diagnostic categories for deployment, store, operator and policy. Disclose no supplied values.

## Risks / Trade-offs

- This checks the observed local prerequisites. Actual service startup, HTTPS, network routing, user authentication and Google permissions require their own checks. A change after startup is handled by the existing runtime gates.
- A store without the singleton settings row needs initialization before the pilot can validate its policy.
