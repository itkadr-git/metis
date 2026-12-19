## Why

The ChatGPT/Codex backend rejects function-tool JSON schemas containing look-around regular expressions. Landman exposes such patterns in host-management tools, so direct Responses requests fail before execution with `invalid_json_schema`.

## What Changes

- Remove only unsupported look-around `pattern` constraints from tool parameter schemas during the shared tool normalization pass.
- Preserve supported patterns and every other schema field.
- Apply the normalization to both Responses and Chat Completions traffic.

## Capabilities

### Modified Capabilities

- `responses-api-compat`: Tool schema normalization accepts look-around-containing client schemas without sending unsupported regexes upstream.
- `chat-completions-compat`: Chat function tools receive the same normalization during conversion to Responses.

## Impact

- `app/core/openai/requests.py`
- Unit and public-route integration coverage.
- No setting, dependency, migration, or dashboard change.
