## ADDED Requirements

### Requirement: Cursor model discovery uses the verified personal credential

Cursor discovery SHALL make a bounded redirect-free `GET https://api.cursor.com/v1/models` with the same personal Bearer key used for identity verification and the existing egress guard. It SHALL accept only a nonempty bounded inventory of unique, safe base IDs from `items`. It SHALL NOT publish aliases, variant names, descriptions, arbitrary fields, credential reflections or models requiring Max mode.

#### Scenario: An SDK catalog contains aliases and variants

- **WHEN** a valid catalog contains a base ID with optional variants and aliases
- **THEN** discovery yields only the base ID and requests no additional token exchange or inference

#### Scenario: Discovery cannot establish a usable inventory

- **WHEN** the endpoint redirects, fails, returns an oversized, malformed or duplicate inventory, reflects the credential in an ID, or has no eligible IDs
- **THEN** the connection fails without exposing provider text or forwarding credentials to a redirect target
