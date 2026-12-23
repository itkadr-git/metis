## Decisions

The client carries an opaque `encrypted_content` value in a top-level `reasoning` input item. Process this as an opaque reference. Only Grok output-item completion and terminal output from a successfully settled request establish ownership. Key a bounded 30-minute worker-local index by digests of the value and the authenticated access scope (client key row, permissions, source, public and upstream model). Retain only the provider/account identity and generation guard. Refresh accepted state on successful use. No raw payload, state value, credential or generated cache key belongs in this index or error text.

An unknown, expired, disputed, cross-scope or mixed-owner reference cannot authorize a dispatch. An unavailable original account must not fall through to a sibling. The owner filter precedes decryption; eligibility, occupancy and final grant checks still apply. Recheck state after the egress wait as well. A restart, another worker or eviction can require the client to resubmit a self-contained history. Remote response IDs, uploaded files, turn tokens and hosted object references remain unsupported.

## Verification

Use JSON and SSE on native and v1 HTTP with two synthetic accounts and a loopback provider, plus a competing key. Exercise disabled affinity, concurrent use, pauses, rejected credentials, quota, transient failure, expiry, generation replacement, cancellation, and settlement failure. Ensure supported tool history, explicit cache isolation and WebSocket denial still work.
