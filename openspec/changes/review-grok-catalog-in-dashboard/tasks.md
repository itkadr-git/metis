## 1. Dashboard review

- [x] 1.1 Exercise the public sync action and reproduce direct writes before review. Both public entry points called `/sync` and skipped review.
- [x] 1.2 Use typed preview and conditional apply calls from the saved account and sign-in recovery.
- [x] 1.3 Show source scope, candidates, mapping changes and safe recovery in all supported locales.

## 2. Verification

- [x] 2.1 Verify cancellation, selection, stale plans, permissions and invalidation through the UI tests.
- [x] 2.2 Verify the production build, localization and narrow/wide browser behavior against an isolated API. Russian Chromium at 320×568, 390×844 and 1440×900: three cancellations, two same-name sources, two-tab 200/409/200 after fresh confirmation, reload and device handoff. Verified assignments, operator mappings and both client catalogs with synthetic xAI responses.
- [x] 2.3 Sync the capability and context; validate the change and canonical requirements.
