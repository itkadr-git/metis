## 1. Agent transport

- [x] Implement pinned Agent v1 Run request encoding, Connect framing and text/terminal decoding.
- [x] Use native HTTP/2 egress with bounded, credential-safe streaming and cleanup.
- [x] Add golden-wire, fragmentation, bounds, protocol-failure and cancellation tests.

## 2. Metis integration

- [x] Map Cursor provider leases to the transport and the existing model-source dispatch.
- [x] Add source catalog/configuration, account health settlement and public route regression tests.
- [x] Add dashboard create/edit/mapping configuration for the cursor_subscription kind with localized strings.
- [x] Wire enabled cursor_subscription source models into the /v1/models and Codex catalog projections.
- [x] Preserve other providers' serving isolation.

## 3. Acceptance

- [ ] Perform a live Cursor sign-in with a valid account.
- [ ] Verify real streaming and non-streaming model responses through Metis after deployment.
