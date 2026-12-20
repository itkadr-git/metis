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
