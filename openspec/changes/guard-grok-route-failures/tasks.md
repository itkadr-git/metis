## 1. Regression coverage

- [x] 1.1 Exercise source lookup errors, compact verdicts and chat isolation at public HTTP routes. Before the fix eight catalog failure cases returned 500, live compact returned 503 and two Chat cases reached the subscription dispatch spy.
- [x] 1.2 Cover direct WebSocket, forced models, reuse and the ordinary subscription fallback control. Six Grok scenarios failed before the change, including both direct routes using bounded receives.

## 2. Guard changes

- [x] 2.1 Reserve the WebSocket name before catalog reads.
- [x] 2.2 Fail closed on HTTP lookup errors; distinguish compact and reject unsupported Chat requests.

## 3. Verify

- [x] 3.1 Check route regressions, neighboring selectors and reservations in isolated tests. Passed 48 targeted, 185 neighboring and 2 additional trailing-slash and model-policy cases on temporary SQLite.
- [x] 3.2 Sync canonical requirements and context and run OpenSpec, lint and type checks. Strict change and model-source-routing validation, 80/80 canonical specs, make lint, ty and git diff --check passed.
