## 1. Public regressions

- [x] 1.1 The normal multi-turn exchange passed both HTTP paths before changes. Six sparse lifecycle cases and two Grok override cases failed; the Kimi decoder missed terminal-only calls and rejected an isolated done event.
- [x] 1.2 Captured replacement of the submitted instructions and function input by overrides. Added explicit pairing and remote conversation guard cases.

## 2. Implementation

- [x] 2.1 Validate function-call identities before account selection and reservation on both HTTP surfaces.
- [x] 2.2 Preserve history, tool fields and ordinary source options on the wire. Both local HTTP conversations and both override regressions passed, with one final answer and settlement per turn.
- [x] 2.3 Repair absent SSE function lifecycle boundaries. Kimi Code's Responses decoder at d8710445fc initially failed 4/24 local cases. A partial conflict later exposed a gap in both SSE paths. All 40 final JSON/SSE cases decoded two exact calls and one finish after stopping suffix delivery across a gap.

## 3. Verification

- [x] 3.1 Temporary SQLite: 56 retained history tests plus one local decoder export, then 395 neighboring checks (Grok JSON/SSE, source dispatch, key policy, HTTP and WebSocket routing). Synthetic provider; live subscription acceptance is separate.
- [x] 3.2 Canonical requirements and context synced. Strict change and model-source-routing validation, 80/80 regular canonical checks, make lint, ty and git diff --check passed.
