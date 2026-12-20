## Why

Native transport failures currently collapse into static messages and generic `failure_detail` values. Operators cannot distinguish HTTP/2 protocol termination, TLS failure, or socket reset from request logs.

## What Changes

- Add an optional bounded failure detail to native helper error events.
- Preserve typed h2 reason, rustls error, or std::io error kind without forwarding URLs, credentials, or request contents.
- Carry that detail through the Python transport errors into the existing request-log field without changing public error responses or retry policy.

## Capabilities

### Modified Capabilities

- `outbound-http-clients`: credential-safe native transport diagnostics.

## Impact

Rust/Python native error protocol and request-log metadata. No new setting or migration.
