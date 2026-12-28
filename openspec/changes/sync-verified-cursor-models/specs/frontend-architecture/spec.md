## ADDED Requirements

### Requirement: Cursor account setup distinguishes discovery from permission

The dashboard SHALL show the confirmed public models or a specific next action in the Cursor login result and provider account list. It SHALL distinguish discovery from client assignment and successful inference. Browser and manual enrollment and relevant lifecycle changes SHALL refresh affected account, source, model and API-key views.

#### Scenario: An operator connects Cursor

- **WHEN** browser approval or personal-key onboarding returns a configured account
- **THEN** the operator sees the public model names and how to assign the source to a client key without having to reload

#### Scenario: Catalog or configuration requires attention

- **WHEN** discovery fails or the stored account has no usable model setup
- **THEN** the operator sees localized guidance for the cause, without an inference success claim or provider diagnostics

#### Scenario: An operator compares a Cursor request and its account

- **WHEN** an operator with conversation read and account write permissions compares the account row and request history
- **THEN** the same copyable opaque reference is identified as Cursor on both surfaces and is hidden when either permission is lost
