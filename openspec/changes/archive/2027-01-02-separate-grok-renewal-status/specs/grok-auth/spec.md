## ADDED Requirements

### Requirement: Grok setup distinguishes renewal progress from manual sign-in

Grok account setup SHALL report a current expired grant's renewal separately from manual sign-in. Only an active account with a matching successful grant observation may show renewal progress. The server SHALL keep expired models unavailable, expose only safe reasons and a UTC retry boundary, and never initiate recovery on read.

#### Scenario: An exchange is in progress or awaiting retry

- **WHEN** a current exchange has been claimed for less than a minute or a temporary HTTP failure has scheduled its one retry
- **THEN** setup reports `syncing` with `accessRecovery` of `renewing` or `retry` respectively, and only the latter includes `retryNotBefore` at the scheduler's earliest permitted time
- **AND** passing that boundary alone does not mean another exchange has started

#### Scenario: Recovery needs operator action

- **WHEN** the current grant is rejected, the retry is exhausted, an exchange is unconfirmed or its claim reaches one minute without a result
- **THEN** setup requires sign-in and identifies the safe outcome; an old attempt cannot override a newer grant or inactive lifecycle
- **AND** renewed access followed by failed catalog discovery presents a catalog action instead
