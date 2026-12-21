## ADDED Requirements

### Requirement: Google first-party OAuth trust warning is actionable

The Gemini flow SHALL recognize Google's explicit warning to confirm that Gemini Code Assist or CLI was downloaded from Google, including the observed Indonesian wording. It SHALL select `Login` in that exact consent context even while the page reports a loading control. Unrelated warnings SHALL NOT acquire a new automatic login action.

#### Scenario: First-party warning continues OAuth

- **GIVEN** the recognized Google first-party warning with `Login` and a loading indicator
- **WHEN** the flow evaluates it during OAuth
- **THEN** it clicks `Login` and continues the existing authorization flow
