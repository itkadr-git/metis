## Design

### The profile lives on the descriptor, not in call sites

The descriptor is already the immutable, reviewed-per-release declaration of
what a provider is and can do. A `refresh_required: bool = True` field
keeps that shape: dataclass default supplies the required profile for the
four providers that always mint refresh tokens, and the two profile-optional
providers (`cursor`, `github_copilot`) override it explicitly at declaration
time. Onboarding resolves the descriptor through the registry anyway, so the
flag is checked at the single place credentials are validated -- no parallel
mapping of provider keys to rules anywhere else.

### Absent means None, blank means invalid

Two distinct refresh inputs must not collapse:

- absent (`None`) -- legitimate for a profile-optional provider; stored as a
  NULL column;
- present but blank (`""`, whitespace) -- a mistake or a smuggling of a
  sentinel value; refused for every provider, required or optional, with the
  same safe role-naming error the other credential fields use.

This keeps the plaintext discipline intact: nothing empty is encrypted into
a meaningless ciphertext, and NULL in the store reads back as `None` on
`ProviderAccountCredentials`, so consumers cannot mistake it for a real
token.

### Nullable column through the batch convention

`provider_accounts.refresh_token_encrypted` is the only column that moves to
nullable. SQLite cannot `ALTER COLUMN` in place, so the revision follows the
project's established `op.batch_alter_table` convention (as
`20260309_000000_request_logs_nullable_account_id` does), which Alembic
renders as a native `ALTER COLUMN ... DROP NOT NULL` on PostgreSQL. The
downgrade restores `NOT NULL`; it refuses the move only implicitly through
the database if NULL rows exist, so the downgrade test seeds a refresh value
before stepping back down. Existing rows are untouched: no backfill is
possible or needed -- there is no sentinel value to invent.

### Backup compatibility is derived, not duplicated

The backup codec derives required provider-account fields from the ORM
mapper's nullability. Once the model declares
`refresh_token_encrypted: Mapped[bytes | None]`, legacy documents (refresh
always present) keep decoding, and documents produced after this change may
carry `null` for the wrapper object, which the typed decoder already accepts
for nullable bytes columns. Restore writes the decoded dict straight onto
the row, so a NULL round-trips without restore-specific code.

### Out of scope, by design

No exchange client, UI, serving, routing or scheduler change consumes the
new profile yet; the next Cursor/Copilot integration changes will onboard
profile-optional accounts through the existing seams.
