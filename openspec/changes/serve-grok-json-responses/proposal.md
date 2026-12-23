## Why

An explicit `stream: false` is rejected before Grok selection. Omitting the flag on `/v1/responses` can instead route a selected Grok model through generic JSON forwarding. Both clients need the same account, model mapping and usage contract as the supported SSE path.

## What Changes

- Serve JSON and SSE from a single Grok stream per request. Preserve the native and v1 defaults and the public model name.
- Require the same capabilities, key policy and active model grant for either format. Keep stateless continuity refusals.
- Bound the terminal projection and fail closed on missing, failed or malformed terminal events. Use the existing source dispatch for cancellation, settlement and logging.

## Impact

- Capability: `model-source-routing`.
- Affected code: Grok serving adapter, HTTP Responses selection and dispatch, transport guidance and public route tests. No schema or provider configuration change.
