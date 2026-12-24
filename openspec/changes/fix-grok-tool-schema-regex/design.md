# Design

## Context

The Grok HTTP client already shapes one request body before choosing the routed or direct HTTP transport. Tool policy, history, and cache comparisons happen before that boundary.

## Decisions

When a function parameter schema in `tools`, `additional_tools` or `tool_search_output` contains an unescaped Unicode property escape, replace that schema with a relaxed structural form. Preserve `type`, `title`, `description`, `enum`, `const`, `default`, `examples` and named object properties. Drop composition, negation, references, regexes and all other validation keywords. An object carrying `$ref`, `$dynamicRef` or `$recursiveRef` becomes an empty schema because sibling-key semantics differ between JSON Schema drafts. Unaffected schemas retain their original form. The transformation is non-mutating and leaves shared request and tool policy unchanged.

## Risks / Trade-offs

Partial normalization is unsafe: deleting a regex under `not` can reject every value, deleting that `not` can leave dangling references, and removing a constraint from one `oneOf` branch can make multiple branches overlap. A supported equivalent for arbitrary Unicode categories does not exist in the adapter. The relaxed schema therefore retains the information the model needs to identify arguments and their object-property types while deliberately dropping provider-side validation. The executing tool remains responsible for enforcing the original argument constraints.
