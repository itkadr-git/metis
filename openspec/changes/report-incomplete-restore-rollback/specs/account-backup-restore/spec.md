## ADDED Requirements

### Requirement: Dashboard distinguishes rollback failure from completed rollback

If restore fails and compensation also fails, `POST /api/backup/restore` MUST return HTTP 409 with code `backup_rollback_failed` and a fixed warning to inspect the database for partial changes. The dashboard MUST invalidate settings, account-selection and upstream-route caches and MUST NOT record restore success. A completed rollback MUST retain HTTP 409 `backup_restore_failed`.

#### Scenario: Compensation cannot restore an updated row

- **GIVEN** a restore has already committed changes and verification fails
- **WHEN** writing the previous values fails during rollback
- **THEN** the operator sees `backup_rollback_failed` and a manual inspection instruction without exception or backup data
- **AND** subsequent reads refresh the affected caches and the restore produces no success audit event

#### Scenario: Compensation succeeds after verification fails

- **WHEN** verification fails and compensation restores the previous values
- **THEN** the dashboard reports `backup_restore_failed` and confirms the rollback
- **AND** the database matches its pre-restore state and no success audit event is recorded

#### Scenario: An earlier deletion was waiting for background processing

- **GIVEN** a previously exported account was subsequently marked for deletion
- **WHEN** importing the earlier backup fails verification and compensation succeeds
- **THEN** the original deletion timestamp and history choice survive and the account remains absent from exports
