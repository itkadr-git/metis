# Queue progress and ownership

Account discovery and starting a queued attempt have separate scan budgets. The queue reader remembers the number of the first deferred candidate after a full page of blocked entries. The next eligible scan starts there; a removed candidate, a successful claim, the end of the list or a process restart returns the scan to the head. This cursor is in memory only. A shared start delay pauses the scan without rotating it. The store enforces the timing rules under its file lock.

Each record keeps its identity even when its private file is unreadable, so a matching email cannot redirect an existing binding to another record. An unreadable record is ineligible until repaired. An active lease remains exclusive. A task cancelled before its coroutine starts needs a completion hook to settle its matching lease; the normal coroutine cleanup covers a worker that has started.

The sole exception to ownership fallback is an exact duplicate of the same upstream identity: non-empty ChatGPT account ID, normalized email, and workspace ID must all match the listed owner. Browser onboarding then uses the repository's identity-aware upsert, which refreshes the canonical row and consolidates duplicates with usage attribution. Email-only matches remain forbidden, and ordinary dashboard imports do not enable this reconciliation.


## Federated sign-in redirect

For example, Google's email-or-phone identifier can look like an OpenAI phone verification form when only the input label is considered. The worker distinguishes the known Google route by host and path. The native OpenAI entry point is already allowlisted; the recovery needs no new browser origin. A recurring redirect leaves the browser open for a provider-assisted sign-in. See the [recovery requirement](spec.md#requirement-bounded-recovery-from-google-sign-in-identifier).
