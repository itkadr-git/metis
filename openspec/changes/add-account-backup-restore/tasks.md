## 1. Specification

- [x] 1.1 Define export format, bounds, manifest, and validation rules.
- [x] 1.2 Define ciphertext preservation, key fingerprint gate, and rollback semantics.
- [x] 1.3 Define identity handling, settings references, and the offline boundary.

## 2. Implementation

- [x] 2.1 Add `app/modules/backup/codec.py`: versioned bounded JSON encode/decode with column-driven validation.
- [x] 2.2 Add `app/modules/backup/service.py`: `create_backup` and `restore_backup` with snapshot/apply/verify/compensate.
- [x] 2.3 Add `app/modules/backup/errors.py` and package exports; no API surface.

## 3. Verification

- [x] 3.1 Unit tests: round trip, ciphertext fidelity, manifest counts, bounds, plaintext refusal, validate-before-write.
- [x] 3.2 Unit tests: slot-upsert merge, same-id update, deletion-marker handling, key mismatch, dangling references.
- [x] 3.3 Unit tests: compensating rollback for account apply failures and verification failures.
- [x] 3.4 Run `uv run ruff check`, `uv run ruff format --check`, `uv run ty check`, focused pytest.
- [x] 3.5 Run `openspec validate add-account-backup-restore --strict` and `openspec validate --specs`.

## 4. Provider accounts increment

- [x] 4.1 Preserve provider identity, metadata, lifecycle and credential ciphertext in backward-compatible version-1 documents.
- [x] 4.2 Restore provider accounts by composite identity with validation, bounds, key gating, post-checks and compensating rollback.
- [x] 4.3 Cover round trips, legacy documents, invalid states/providers, duplicate identities, plaintext refusal, bounds and rollback.
- [x] 4.4 Enforce the restorable-column allowlist even for fields present on the ORM model.

## 5. Dashboard operator surface

- [x] 5.1 Add `app/modules/backup/api.py`: preset-admin export served as a no-store attachment with a safe generated filename, and a restore route reading its JSON body under the codec byte bound.
- [x] 5.2 Map validation, key-mismatch and restore errors onto fixed dashboard envelopes without exception internals; never log payload contents or credentials.
- [x] 5.3 Invalidate settings, account-selection and upstream-route caches through the shared mechanisms after a successful restore; audit both operations with identity and counts only.
- [x] 5.4 Wire the router into `app/main.py` behind `require_preset_admin` plus per-route admin and write gates; no frontend changes.
- [x] 5.5 Integration tests on the real routes: admin/write/preset-admin denial, export content, disposition and no-store headers, restore round trip with cache invalidation, invalid payload, wrong key, oversized payload, and audit rows without secrets.
- [x] 5.6 Update the canonical `account-backup-restore` spec: replace the offline/no-route requirement with the operator-surface, cache and audit requirements.

## 6. Provider activation increment

- [x] 6.1 Export activation rows as an optional, paired version-1 section with their manifest count; historical documents without the section stay valid.
- [x] 6.2 Decode activations fail-closed: registered provider, program declared by that provider, declared activation state, non-empty keys, unique triples, activation row bound.
- [x] 6.3 Restore activations after their parent account rows, upsert only listed triples, keep unlisted rows, refuse a missing parent with compensating rollback, and report created/updated triples.
- [x] 6.4 Cover round trips, legacy documents, undeclared programs/states, duplicate identities, overcount bounds, parent refusal and rollback in the unit suite; audit details carry activation counts.
- [x] 6.5 Sync the canonical `account-backup-restore` spec with the actual activation behavior.
