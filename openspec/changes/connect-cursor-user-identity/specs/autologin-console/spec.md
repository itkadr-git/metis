## ADDED Requirements

### Requirement: The console exposes the dedicated Cursor connection method

An authorized operator SHALL be able to select Cursor from the automatic sign-in console. The console SHALL identify personal-key import explicitly and open the same dedicated import as the provider accounts section. It SHALL NOT send Cursor credentials to the batch endpoint or enqueue any password login for Cursor.

#### Scenario: An operator chooses Cursor

- **WHEN** the operator selects Cursor in the sign-in console
- **THEN** the personal-key connection is available without a local ID, password batch, TOTP or SMS inputs
- **AND** submitting the key uses the dedicated Cursor onboarding API and leaves the password queue untouched
- **AND** the Cursor view hides other providers' queue, browser controls and SMS settings until the operator changes the service back

#### Scenario: A provider switch drops sensitive form state

- **WHEN** the operator leaves the Cursor method for a different provider
- **THEN** no Cursor key is available in the batch form and no batch is automatically submitted
