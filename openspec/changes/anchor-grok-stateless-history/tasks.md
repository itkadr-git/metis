## 1. Reproduce

- [x] 1.1 Six public regressions failed before implementation. Both loopback series sent six requests but lacked a history-derived cache key, including after appending and trimming messages.

## 2. Implement

- [x] 2.1 Derive tenant-scoped keys from retained conversation evidence and record content-free outcomes.
- [x] 2.2 Publish successful windows once and guard against late or failed updates.

## 3. Verify

- [x] 3.1 Both six-request loopback series retained the route and cache key across appends, a leading trim and replay. Summaries reset the key. Verified scope separation, ambiguous matches, TTL and eviction.
- [x] 3.2 Verified that a disconnected client, a late branch and a failed usage settlement cannot replace the last successful history. The disconnected turn released its reservation and account slot.
- [x] 3.3 Synced model-source-routing and context. Passed 57 history and Codex checks and 253 adjacent checks including cancellation, public Responses, source dispatch and WebSocket guards. Strict change and canonical validation, 80/80 regular specs, make lint, ty and git diff --check passed.
