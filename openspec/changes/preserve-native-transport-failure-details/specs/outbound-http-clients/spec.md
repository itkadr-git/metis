## ADDED Requirements

### Requirement: Native transport failures preserve a credential-safe cause

Native helper errors MUST carry an optional bounded cause derived only from known HTTP/2 reasons, rustls variants, or std::io error kinds. Unknown error types MUST omit the detail. The existing failure phase and retry policy MUST remain unchanged.

#### Scenario: HTTP/2 failure has a typed cause

- **WHEN** a native request fails with an h2 error carrying a known reason
- **THEN** the helper reports that reason as a bounded failure detail
- **AND** the request log retains it

### Requirement: Native transport diagnostics exclude sensitive text

The detail MUST exclude request and response contents, URLs, credentials, email addresses, and arbitrary error messages. It MUST use the existing request-log `failure_detail` field without entering the public downstream error payload.

#### Scenario: Socket reset does not expose its message

- **WHEN** a native request fails with `std::io::ErrorKind::ConnectionReset`
- **AND** the original error display text contains a host or other sensitive text
- **THEN** only the error kind is retained

#### Scenario: Unknown error display text is not forwarded

- **WHEN** a native request fails with an error outside the supported typed categories
- **AND** its display text contains arbitrary sensitive data
- **THEN** no detail is manufactured from that text

#### Scenario: Public response remains unchanged

- **WHEN** a native transport failure reaches a client
- **THEN** the public error envelope and retry disposition remain the same
- **AND** the typed detail is confined to operational metadata
