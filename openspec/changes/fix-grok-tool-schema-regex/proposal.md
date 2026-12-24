## Why

The Grok CLI chat proxy rejects a Responses request before sampling if a function parameter schema contains a Unicode property escape in `pattern`. This blocks tools such as `CreateHostCard` even though their declarations work with other providers.

## What Changes

- Replace function parameter schemas containing incompatible Unicode patterns with relaxed structural schemas in top-level, supplemental and searched declarations.
- Preserve argument names, structural types, annotations, the original request, unaffected schemas and non-Grok behavior.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: Define Grok-only compatibility for function parameter regex patterns.

## Impact

Both Grok Responses entry points share the outbound adapter. No configuration or dependency changes are required.
