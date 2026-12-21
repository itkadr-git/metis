## ADDED Requirements

### Requirement: Shared Google Authenticator method selection

The Antigravity flow SHALL inherit the Gemini driver's exact Authenticator-app method selection before using the stored TOTP secret. No Antigravity-specific OAuth callback rule SHALL be relaxed by this shared sign-in change.

#### Scenario: Antigravity receives the shared Authenticator choice

- **GIVEN** an Antigravity sign-in on Google's method-selection page
- **WHEN** the Authenticator-app control is present
- **THEN** the shared flow selects it and continues to the existing TOTP input
