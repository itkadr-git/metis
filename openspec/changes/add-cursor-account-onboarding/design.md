## Design

### One exchange, one proof, then persistence

The exchange POST carries a credential, so it runs exactly once per call
with no retry -- the client's own single-shot discipline. The usage fetch
is the access proof: it exercises the exchanged access token against a
read-only endpoint before anything is written. Persistence happens only
after both succeed, so a failed exchange or proof leaves the store and the
audit log untouched and the operator simply retries with a fresh call.

### The profile contract is borrowed, not duplicated

The Cursor descriptor already declares `refresh_token_required=False`, and
the onboarding service already accepts an absent refresh token on a
profile-optional provider. The workflow constructs the import with
`refresh_token=None` and lets the existing validation decide; no parallel
rule table, no sentinel value, no repository or migration change here.
This change therefore depends on `add-optional-refresh-credential-profile`
landing first (or together with it in canonical main).

### Identity is never invented

The exchange returns only an access token: there is no verifiable upstream
subject to claim. The workflow records `identity_subject=None` and uses
the operator-supplied opaque account key unchanged, so the store's
duplicate-subject machinery stays out of the flow and the identity is
exactly what the operator typed. Deriving an account key from the token or
the usage data would fabricate an identity the product cannot verify.

### Usage exposure is numeric-safe by construction

The client snapshot's text fields (`displayMessage`, `limitType`) are
provider-controlled strings; everything else in the snapshot is declared
numbers, cycle bounds, or a boolean. The projection dataclasses copy only
the safe fields, so a response schema cannot render upstream text, and the
raw payload never leaves the client module.

### Serving stays out

Cursor request serving is deliberately unimplemented: upstream account
limits are a documented risk. The route onboards an account and reports
its usage; it never joins routing, selection, or any serving path, and no
capability beyond the store's onboarding contract is claimed.

### Errors map onto the existing dashboard envelopes

Client failures answer `DashboardUpstreamError` with the client's fixed
credential-safe message and allowlisted code; framework refusals reuse the
surface's existing error mapping. Both write nothing and leave no audit
event behind.
