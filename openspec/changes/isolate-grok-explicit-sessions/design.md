## Identity

Use the existing normalized process and thread headers. A thread within a process is distinct from a process alone. Otherwise prefer the session header, the client's prompt cache key, then X-Grok-Conv-Id. Include the authenticated key row ID, effective source and model permissions, source ID and exact public and mapped models. Use unambiguous tuple serialization and separate versioned namespaces for local selection and upstream cache identity. Never send the raw seed. The local preference stores only an opaque digest and a provider-account identity. A common prefix does not establish a session.

## Selection

Use the enabled dashboard sticky-threads policy and cache affinity age. Limit the process-local preference table to 4096 entries, age entries using the pool clock and evict least recently used entries. The preferred account ranks first among eligible free candidates. A busy preferred account allows a temporary alternate without moving the conversation. When no eligible preference exists use normal fair ordering. Only successful outcomes can establish or renew a preference. Expiry or a disabled preference cannot change the independently derived wire key. Existing hard continuity denials run first.

## Verification

Exercise both HTTP formats, mixed explicit conversations and different client keys. Compare provider-side identifiers on a local relay; compare actual model and account choices independently. Include temporary occupancy, disabled preferences, failures, expiry, model and scope changes and unscoped calls. No local routing assertion counts as a provider-reported cache hit.
