## 1. Code Assist transport

- [x] Implement pinned account discovery, onboarding, generation and streaming clients.
- [x] Add route/direct-egress guards, credential-safe errors, bounded parsing, deadlines and cleanup.
- [x] Cover wrapped responses, fragmented SSE, malformed input, upstream status classes and cancellation.

## 2. Responses adapter and account lifecycle

- [x] Translate Responses history, instructions, text/images and function tools into Code Assist requests.
- [x] Project streaming and non-streaming Gemini results, usage and failures into Responses contracts.
- [x] Discover or onboard the account project and persist only verified credential/project changes.
- [x] Integrate the provider serving pool, bounded refresh/retry and health settlement.

## 3. Source configuration and routing

- [x] Add `gemini_subscription` validation, repository ownership, route dispatch and WebSocket isolation.
- [x] Add reserved `gemini/<slug>` ids and mandatory upstream mappings.
- [x] Add localized dashboard create/edit support and catalog projections.
- [ ] Add route-level success, refusal, ownership, refresh, health and cleanup regression tests.

## 4. Verification and release

- [ ] Run focused backend/frontend checks, strict OpenSpec validation and an independent review.
- [ ] Build an isolated candidate and deploy the reviewed commit with backup and rollback.
- [ ] Perform live Gemini sign-in and verify project/tier discovery.
- [ ] Verify real streaming and non-streaming answers, image input and function-tool round trips.
