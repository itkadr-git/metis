## 1. Local transfer

- [x] 1.1 Add the Gemini Web inventory table and a guarded downgrade. Cover the release chain and rollback.
- [x] 1.2 Implement preview, explicit atomic apply, duplicate and conflict handling, and aggregate auditing.
- [x] 1.3 Expose the private administrator inventory after source removal with a distinct unverified state.

## 2. Verification

- [x] 2.1 Verify schema, replays, competing imports, and data isolation with throwaway SQLite and PostgreSQL stores.
- [x] 2.2 Sync the spec, context and operator instructions; validate and exercise the built package with 52 synthetic profiles.
