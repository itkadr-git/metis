## 1. Composition

- [x] 1.1 Assemble the source-only candidate with shared storage, verified Grok paths and Codex fixes.
- [x] 1.2 Verify specialized connector exclusions, source creation boundaries, version alignment and end-to-end Grok behavior in the assembled application.
- [x] 1.3 Restrict dashboard actions to the released integrations and verify the frontend build and routes.
- [x] 1.4 Reproduce missing Russian strings, preserve plural forms and formatted filters, and verify Russian screens.

## 2. Compatibility

- [x] 2.1 Verify inactive stored provider data, access policy, queue and restoration boundaries.
- [ ] 2.2 Verify the Codex controls, history, file, image and incident scenarios on the candidate.
  - [x] 2.2.1 Verify deferred queue entries, timing gates, isolated credential failure and early cancellation.
  - [x] 2.2.2 Verify Codex session continuity, cache controls and file ownership on isolated fixtures.
  - [ ] 2.2.4 Compare with the running baseline on matched real traffic after rollout approval.
  - [ ] 2.2.3 Verify the image, incident and full recovery scenarios.
- [ ] 2.3 Validate specifications and check the final candidate tree.
