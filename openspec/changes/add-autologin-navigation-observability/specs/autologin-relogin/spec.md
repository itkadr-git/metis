## MODIFIED Requirements

### Requirement: No secret disclosure

The tick result and scheduler logs SHALL contain only autologin record numbers, counts, and skip reasons; they SHALL NOT contain emails, passwords, TOTP secrets, refresh tokens, or any credential material. Browser navigation audit logs SHALL contain only the internal client hostname and target hostname after an accepted navigation; they SHALL NOT contain the target path, query, fragment, device code, page text, form values, or access tokens.

#### Scenario: Report without secrets

- **WHEN** a tick maps accounts holding stored credentials
- **THEN** the tick result and every log line contain no credential or email values

#### Scenario: Accepted navigation is audited without URL secrets

- **GIVEN** a browser navigation URL containing a path, query, and device-specific value
- **WHEN** the browser agent accepts the navigation
- **THEN** the audit log contains only the internal client and target hostnames and none of the path, query, or device-specific value

#### Scenario: Rejected navigation is not reported as accepted

- **WHEN** the browser agent rejects a navigation
- **THEN** no accepted-navigation audit entry is emitted
