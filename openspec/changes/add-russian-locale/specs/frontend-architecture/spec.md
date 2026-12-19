## ADDED Requirements

### Requirement: Dashboard localization

The frontend SHALL provide a complete Russian (`ru`) translation resource alongside the existing English, Simplified Chinese, and Korean resources.

#### Scenario: Russian explicitly selected

- **WHEN** an operator selects Russian in the desktop or mobile language selector
- **THEN** the dashboard uses the Russian resource and persists that selection through the existing language preference mechanism

#### Scenario: Russian browser locale detected

- **WHEN** the detected browser locale is `ru` or a regional Russian variant such as `ru-RU`
- **THEN** the frontend normalizes it to the supported `ru` resource

#### Scenario: Unsupported locale detected

- **WHEN** the detected locale has no supported resource
- **THEN** the frontend continues to fall back to English

#### Scenario: Resource parity

- **WHEN** the Russian resource is validated against English
- **THEN** it contains every English translation key and preserves every interpolation placeholder
