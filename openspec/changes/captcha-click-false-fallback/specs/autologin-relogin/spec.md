## ADDED Requirements

### Requirement: Rejected native CAPTCHA action falls back to measured coordinates

When the browser agent's native CAPTCHA action is unavailable or returns `false`, the browser client SHALL issue the measured coordinate click supplied by the sign-in driver. A successful native action SHALL complete without a second click, and transport or protocol failures SHALL NOT trigger a fallback click.

#### Scenario: Native action rejects a visible checkbox

- **GIVEN** the sign-in driver supplies measured coordinates for a visible CAPTCHA checkbox
- **WHEN** the native CAPTCHA action returns `false`
- **THEN** the client issues exactly one click at those coordinates and reports the fallback as accepted

#### Scenario: Native action succeeds

- **WHEN** the native CAPTCHA action returns `true`
- **THEN** no coordinate click is issued

#### Scenario: Transport failure remains an error

- **WHEN** the native CAPTCHA action fails at the transport or protocol layer
- **THEN** the client raises the browser control error and does not issue a fallback click
