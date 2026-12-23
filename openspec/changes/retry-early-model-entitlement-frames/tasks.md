# Tasks

## 1. First-event rejection

- [x] 1.1 Reproduce the typed first-event failure in both HTTP surfaces and compare successful HTTP status rejection controls on both versions.
- [x] 1.2 Match the requested model on the first frame and verify typed and message-only variants, owner pins, response IDs, output, policy and the failover switch against the loopback provider.
- [x] 1.3 Retain model failure semantics through refresh and exhaustion; verify one replacement, last error, released leases and per-key accounting.
- [x] 1.4 Sync the contract and client guidance; compare strict validation with the baseline warnings.

## 2. Integration checks

- [x] 2.1 Run formatter, lint, type, architecture, cancellation and timing checks and adjacent retry/transport tests.
- [x] 2.2 Verify the packaged code and run the entitlement regression from the installed wheel.
