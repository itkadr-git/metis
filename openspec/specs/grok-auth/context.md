# Grok account setup

See [authorization requirements](spec.md) and [model discovery](../grok-model-source/spec.md).

## Operator flow

A completed device poll yields `status: success` once the authorized account has been saved. Its separate `sourceSetup` describes model discovery. The dashboard renders the same structure from the account list. A saved account without a catalog starts at `not_synced`.

Example: the provider becomes unavailable after issuing a grant. The account stays saved. `sourceSetup.status` shows `catalog_unavailable`. The retry action, like the sync button on a saved account, opens the [catalog comparison](../grok-model-source/context.md) using `POST /api/provider-accounts/grok/auth/sync/preview`. An operator with write access reviews the affected public names and the source for the entire pool. Selecting a different source requests another preview; cancelling discards it. Changing the owner may remove access for keys assigned only to the previous source.

Confirmation sends only `accountKey`, `sourceId` and `revision` to `/sync/apply`. A conflict or uncertain result requires a fresh comparison before another confirmation. The panel refreshes the account, model sources, models and key lists after application. The immediate `/sync` endpoint remains available for existing API clients.

## Client access

After a successful poll with a saved account and setup information, or from the account row, the dashboard reads current Grok account facts. An eligible operator can choose an existing key or open the APIs page to create one. The preview shows exact public model names shared by the account, the key allowlist and its enforced model. Source assignment covers the pool, not just the selected account. A key with no previous source restrictions can lose access to other sources when the first explicit selection is saved; review the difference in the [key editor](../api-keys/spec.md).

The proposal uses the original policy for conflict detection. Before submitting it the dashboard reads the account again and discards a stale proposal if the source, public model set or active state changed. The separate key update enforces its own policy precondition. These two requests are not one transaction: discovery and serving still check current eligibility. A listed model or a saved assignment alone does not establish a successful inference request.

## Account references in request history

The account list and the [request log](../model-source-routing/spec.md) share a local reference for Grok. Copy the full reference from an account and paste it into request-log search. Both conversation read and account write access are required. The reference stays with a stored row across grant refreshes. A new row, even with the same provider account key, gets a different reference. Old requests without a recorded reference cannot be assigned from the current inventory.

## Expired access on a managed pool

The [Guardian renewal pass](spec.md#requirement-auth-guardian-renews-expired-managed-grok-access) is separate from dashboard sign-in and the initial discovery task. The leader checks up to eight expired, previously confirmed grants per pass, at startup and roughly one minute after each pass. The dashboard's Auth Guardian switch controls admission. A disabled election leaves renewal manual. An explicit HTTP 429 or server failure allows one further attempt after at least five minutes. A claimed exchange with an uncertain result stays consumed across restarts; an operator can authorize the same identity again.

For example, `grok/local` was previously mapped to an account's `alpha`. After expiry the key loses that model. A successful exchange stores the new grant and fences the old inventory together; confirmation of `alpha` restores `grok/local` on the same assigned key. A newly observed name without a mapping requires the normal catalog review. Failed discovery after rotation leaves the account saved with an independent catalog action. The service uses the original subject and fixed OAuth endpoint, and the account and attempt checks keep late results from modifying a replacement.

## Renewal status in Accounts

The [access recovery detail](spec.md#requirement-grok-setup-distinguishes-renewal-progress-from-manual-sign-in) is optional. For example, a 429 received at 10:03 UTC yields `status: syncing`, `accessRecovery: retry`, `retryNotBefore: 10:08 UTC` (encoded as an ISO timestamp). The account remains in the retry filter until the next eligible pass claims it. The time is a lower bound, not a scheduled appointment. The list refresh reads stored status; it cannot start an exchange.

A claimed attempt older than the one-minute status window is unconfirmed. A rejected grant, an exhausted retry and an unconfirmed renewal each need sign-in. An account with fresh access and unavailable discovery instead needs a catalog check.

## Recovery and limitations

The per-flow lock prevents a second poll from exchanging an already-used code. If a disconnect interrupts discovery, the saved identity remains usable for a separate sync. A paused account requires an explicit resume. `source_disabled` and `review_required` direct the operator to source configuration; `reauth_required` directs them to review authorization. A configured source still needs explicit key assignment.
