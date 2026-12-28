# Tasks

## 1. Server and SDK

- [x] 1.1 Cover missing start route, one-time approval, credential privacy, denial, cross-session isolation, cancellation and timeout on the protected HTTP surface.
- [x] 1.2 Add the isolated Cursor SDK process and pinned packaging. Verify the SDK method and abort on a network-disabled fixture, and test malformed input and process reaping.
- [x] 1.3 Add session-bound start, poll, cancel and lifecycle cleanup. Exercise the public routes against an isolated database, including expiry during verification and simultaneous polls.

## 2. Dashboard

- [x] 2.1 Expose browser approval and the manual alternative in the shared form. Cover pending, completion, safe failures, cancel, discard of stale results and method switching in component tests.
- [x] 2.2 Verify the Russian browser journey on desktop and compact screens using local fixtures, including both entry points.

## 3. Verification

- [x] 3.1 Synchronize the owning specs and context. Run canonical validation and strict change validation, and review the diff.
- [x] 3.2 Run affected server and UI checks and verify the packaged helper as the non-root runtime user in a network-disabled container.

## Release follow-up

- Verify an actual owner-approved browser login, usage and model access on the approved production candidate before Cursor acceptance.
