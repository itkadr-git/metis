## Context

The same Grok source stream feeds both the JSON collector and SSE wrapper. Only the adapter sees the unredacted structured provider failure. A client may stop consuming the stream immediately upon seeing the terminal.

## Decisions

- Inspect only the designated error object or a flat error event. Use exact codes or a numeric status when there is no code. Do not infer credentials, quota or rate limits from prose, content, extension fields, policy errors or local tool guards.
- Keep one immutable, safe failure description alongside the existing terminal observation. Use the same fixed messages as pre-stream errors. Preserve the upstream transport's actual status; a failure in a 200 stream does not rewrite it. JSON can return the mapped status; already-streaming clients receive the mapped event.
- Pass public Grok health failures back to the dispatch owner for completion after key settlement. Keep the claim until the health operation finishes. Direct stream use and other providers keep their existing lifecycle. Use the existing conditional credential transition and bounded cooldowns. Do not retry a partial answer.
- Follow the api-keys ordering rule: for a pending failure only, wait for a single idempotent release fallback in a fresh session. If neither operation confirms settlement, skip the health write, return the lease and retain the existing tracked cleanup and stale-reservation backstop. Never wait for a long-running persistence retry while holding the lease.

## Verification

Exercise both HTTP endpoints, both response formats, early close, successful and failed reservations, opaque state, local policy guards, redaction and the next eligible account using synthetic upstreams and isolated databases.
