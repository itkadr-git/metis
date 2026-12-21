## ADDED Requirements

### Requirement: Google Authenticator method selection is automated

When Google's two-factor method-selection page offers `Get a verification code from the Google Authenticator app`, the Gemini flow SHALL select that exact control and then use the existing stored-secret TOTP screen. An unknown method page without that control SHALL retain the existing owner-help behavior.

#### Scenario: Authenticator choice leads to stored TOTP

- **GIVEN** a Google method-selection page with the Authenticator-app control
- **WHEN** the flow evaluates it after password sign-in
- **THEN** it clicks the Authenticator-app choice and uses the existing TOTP input on the next screen
