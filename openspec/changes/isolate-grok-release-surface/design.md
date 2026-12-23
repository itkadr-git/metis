## Decisions

Use the existing provider framework for stored identities, backup and lifecycle compatibility. Distinguish provider-specific operations from the generic storage profile. A descriptor is not authorization to enable a connector. Compile the isolated build from the Codex/Grok composition: both Responses routes, the WebSocket guard, key policy, account-specific discovery, request settlement, cache history and pricing are one unit. Include the four dependent migration revisions in order. Retain the standard upstream-compatible source kind and Codex client compatibility paths.

Keep the physical registry and queue distinct from the set of locally executable records. The registry remains the authority for identity matching. A provider absent from a pre-provider row defaults to OpenAI; a conflicting or malformed provider never does. The local view and drain use a filtered projection. Removal of one supported queue entry must preserve entries outside that projection. The existing active-attempt lease still prevents concurrent workers. The Codex scheduler and the offline legacy importer only own OpenAI records.

The account scheduler and worker queue have independent budgets. Resume a truncated drain by queued record identity, so removing an earlier record does not shift the deferred entry. Keep the durable queue in insertion order. The store owns global timing enforcement, and a global wait must not advance the scan. Cancelling a task before its coroutine starts also has to settle the matching lease.

## Verification

Validate the actual candidate, not the development tree. Require a real local HTTP and WebSocket application, a synthetic provider, two client keys, successful discovery and usage attribution, and refusal after revocation. Check exported release metadata and the dashboard build. Exercise upgrade/recovery and legacy rows in isolated stores before an operator rollout.
