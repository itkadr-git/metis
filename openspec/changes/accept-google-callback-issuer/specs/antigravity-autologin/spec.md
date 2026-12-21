## MODIFIED Requirements

### Requirement: Callback history search excludes token parameters

The history finder SHALL match only the pinned callback with authorization code, state and known OAuth metadata fields. The known metadata fields SHALL include Google's standard `iss` issuer field. The finder SHALL refuse access, refresh, device and ID token parameters. Gemini's authorization code finder SHALL remain page-local.

#### Scenario: History contains a token parameter

- **GIVEN** a callback URL containing an access, refresh, device or ID token parameter
- **WHEN** the callback finder searches or parses it
- **THEN** the URL is refused and no token reaches the onboarding exchange

#### Scenario: Google callback contains an issuer field

- **GIVEN** the pinned callback with valid code/state and Google's `iss` metadata
- **WHEN** the callback is read from Chromium history
- **THEN** the code/state pair is accepted and verified through the existing exchange path
