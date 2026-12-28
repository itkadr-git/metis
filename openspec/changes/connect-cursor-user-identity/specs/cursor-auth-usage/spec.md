## ADDED Requirements

### Requirement: Cursor user key owner is verified before exchange

The client SHALL authenticate a bounded, redirect-free `GET https://api.cursor.com/v1/me` with the supplied personal Bearer key under the same egress and error-safety policy as the exchange. It SHALL accept only a positive integer `userId` in the safe integer range, plus an optional well-formed `userEmail` for display. It SHALL NOT return raw upstream text, key metadata or a secret.

#### Scenario: Personal key returns an owner

- **WHEN** the service responds with a positive user ID, an email and key metadata
- **THEN** only the user ID and the validated email are retained and no key metadata is returned

#### Scenario: Missing or malformed user identity

- **WHEN** a team or service credential omits the user ID or the ID is malformed
- **THEN** the client reports a fixed identity error without using email as a fallback

#### Scenario: A redirect or rejection stops verification

- **WHEN** the identity endpoint redirects or rejects the key
- **THEN** no credentials are forwarded to a redirect target and the failure contains no upstream text
