## ADDED Requirements

### Requirement: Indonesian Google account chooser is recognized

The Gemini classifier SHALL recognize the observed `Pilih akun` and `Gunakan akun lain` labels as the existing account-chooser screen. Selection SHALL still require the record's own email tile or the explicit other-account control.

#### Scenario: Localized chooser selects the record's account

- **GIVEN** an Indonesian chooser containing the record's own email tile
- **WHEN** the flow evaluates it during OAuth
- **THEN** it performs the existing confirmed account-selection action without weakening identity matching
