## Design

### One exchange, one proof, then persistence

The exchange POST carries a credential, so it runs exactly once per call
with no retry -- the client's own single-shot discipline. The usage fetch
is the access proof: it exercises the exchanged access token against a
read-only endpoint before anything is written. Persistence happens only
after both succeed, so a failed exchange or proof leaves the store and the
audit log untouched and the operator simply retries with a fresh call. The
store flushes and rereads the row before committing, then detaches it so the
commit cannot expire the returned values; a refresh failure therefore cannot
commit an account that the API would report as unavailable.

### The profile contract is borrowed, not duplicated

The Cursor descriptor already declares `refresh_required=False`, and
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

### The add form narrows for Cursor instead of forking a dialog

The generic token form stays the single add surface: selecting Cursor only
swaps the token block for one write-only API-key input and routes the submit
to the Cursor endpoint. Keeping one dialog preserves the write gate, the
error surface and the clear-on-close discipline for every provider, and the
wrong-provider path stays regression-tested against the generic route. The
API key leaves component state the moment the exchange succeeds, so the
success view that follows carries only the numeric-safe usage summary --
never a credential -- until the operator closes the dialog. Amount integers
stay within the signed JavaScript safe-integer range and cycle bounds within
the JavaScript Date range, so backend acceptance and frontend parsing agree
before persistence. Cursor mutations run with `networkMode: "always"`: an
offline submit fails immediately instead of parking credentials for automatic
replay, and the operator can close the form to clear its state and cache.
