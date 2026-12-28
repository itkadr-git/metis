# Provider account ownership

See the [requirements](spec.md), [personal key proof](../cursor-auth-usage/spec.md) and [sign-in console](../autologin-console/spec.md).

The original Cursor form treated a label as an identity. A changed label could duplicate a grant, and two owners using the same label could overwrite each other. The dedicated import now resolves the provider's numeric user ID before looking up the stored account. Changing the display email has no effect on that match.

For example, importing another personal key for user 42 finds the existing row even when an older client selected an explicit label. A paused account stays paused. An unverified historical label cannot establish ownership; conflicting or ambiguous imports stop with `cursor_identity_conflict`, leaving the existing credentials in place. Resolve the legacy record with the owner before retrying. No bulk migration infers identities from emails.

Import serialization starts only after the remote checks, so contention is confined to the identity lookup and write. Automatic owner verification and model availability are separate checks. The account proof alone cannot grant access to a client key.
