# Queue progress and ownership

Account discovery and starting a queued attempt have separate scan budgets. The queue reader remembers the number of the first deferred candidate after a full page of blocked entries. The next eligible scan starts there; a removed candidate, a successful claim, the end of the list or a process restart returns the scan to the head. This cursor is in memory only. A shared start delay pauses the scan without rotating it. The store enforces the timing rules under its file lock.

Each record keeps its identity even when its private file is unreadable, so a matching email cannot redirect an existing binding to another record. An unreadable record is ineligible until repaired. An active lease remains exclusive. A task cancelled before its coroutine starts needs a completion hook to settle its matching lease; the normal coroutine cleanup covers a worker that has started.

The sole exception to ownership fallback is an exact duplicate of the same upstream identity: non-empty ChatGPT account ID, normalized email, and workspace ID must all match the listed owner. Browser onboarding then uses the repository's identity-aware upsert, which refreshes the canonical row and consolidates duplicates with usage attribution. Email-only matches remain forbidden, and ordinary dashboard imports do not enable this reconciliation.


## Parked sign-ins and pool counts

A challenge waiting for the owner cannot be resolved by another unattended attempt. The [parked state](spec.md#requirement-parked-owner-challenges-require-explicit-intervention) preserves the step when the owner wait ends, including browser loss during email verification. Old failed or expired email waits are held for manual review even if the halt flag is absent. Once the browser has left the challenge, failures use the ordinary policy. A legacy `owner_wait` has no dependable indication of which challenge appeared. The scheduler treats it as parked, and the dashboard leaves its cause unspecified.

The overview counts eligible accounts and [console records](../autologin-console/context.md#email-verification) separately. For example, 184 active accounts plus 11 usable sessions with a reauthentication warning give 195 routing candidates. A limit can change independently of the most recent sign-in attempt. The console reads current state and the dashboard uses the last published snapshot.

## Sign-in measurement availability

The [overview coverage](spec.md#requirement-pool-snapshots-identify-automatic-sign-in-coverage) belongs to one background measurement, separate from snapshot age. For example, 18 accounts can require sign-in in connector mode; there is no internal measurement of how many lack credentials. A readable empty internal registry would instead yield 18 missing credentials and zero ready accounts. A failed registry or queue read affects the optional details for that collection. The next collection tries again. A single unusable private record keeps its existing planner classification. There are no additional network calls or sign-in attempts.

## One observation for all ranges

The [overview ranges](spec.md#requirement-dashboard-ranges-share-one-sign-in-measurement) describe current accounts alongside historical traffic. For example, a stop cleared while the weekly range is being assembled first disappears on the next snapshot, across all ranges together. The local read uses one registry view for provider and queue membership. The view lives only for that measurement; each record’s state can still change while files are being read. The background owner waits for the read on cancellation before leaving the generation. The sign-in executor continues to consult the live store.

## Federated sign-in redirect

For example, Google's email-or-phone identifier can look like an OpenAI phone verification form when only the input label is considered. The worker distinguishes the known Google route by host and path. The native OpenAI entry point is already allowlisted; the recovery needs no new browser origin. A recurring redirect leaves the browser open for a provider-assisted sign-in. See the [recovery requirement](spec.md#requirement-bounded-recovery-from-google-sign-in-identifier).
