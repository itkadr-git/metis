## Context

The account stores the grant. A model source owns operator names, pricing and mappings. The existing managed source uses a fixed ID; a valid manually configured source has a different ID. Changing or generating an ID during a preview would break assignments.

## Decisions

- Protect `POST /api/provider-accounts/grok/auth/sync/preview` like the existing sync action. Accept only `accountKey` and an optional `sourceId`. Return a typed summary, never source URLs, provider errors, raw metadata, credentials or upstream mapping fields.
- Check current account state and source choices before discovery. Present all candidates in stable order when ambiguous. A stale selection must not fall through to a new source. Do not fetch a catalog for an ineligible account or an unresolved or disabled choice.
- Use the existing service egress policy and bounded model client. Release the read transaction before network I/O. Re-read the active grant and candidates afterwards; reject a superseded grant, sync generation or configuration. Never register or finish a sync attempt during a preview.
- Compare observed IDs with all mappings, including disabled ones. A mapping under a custom alias keeps its alias. Reserve every existing public name. A collision on the default name for a new ID requires review. Unconfirmed rows are retained and labeled for this account only.
- A ready plan exposes an opaque comparison revision over the selected grant generation, prior attempt, candidate source state and normalized discovery. Revision is an optimistic concurrency marker, not an authorization capability. Application will require fresh authorization and revalidation.

## Risks

A catalog is a point-in-time observation. Separate provider errors from durable sync state. A preview must not publish the model or alter routing even when the provider rejects the grant. The existing sync action retains its own error and revocation semantics.
