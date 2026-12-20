## Context

`ProviderAccountRepository` and `ProviderAccountOnboardingService` are
finished seams with unit coverage, deliberately without routes. The
missing piece is the operator seam: the dashboard cannot reach the store.
This change adds only that seam and keeps every existing guarantee
unchanged.

## Goals

- One router, three routes, no new persistence and no new settings.
- Responses render identity, metadata, lifecycle state and timestamps
  only; no route touches the credential columns or the decryption
  accessor, so neither plaintext tokens nor stored ciphertext can reach a
  response body, an error envelope, an audit row, or a log line.
- Errors stay safe by construction: framework messages already carry only
  provider keys, account keys and state names, so the mapping chooses
  status and code and passes the message through unchanged.

## Decisions

- **Auth shape mirrors autologin**: router-level
  `validate_dashboard_session` + `set_dashboard_error_format`; every
  route adds `require_dashboard_admin_access`; both mutations add
  `require_dashboard_write_access`; `app/main.py` mounts the router with
  `accounts_api.require_preset_admin` so non-admin preset roles never
  reach the surface.
- **Onboard response rereads the stored row** through
  `repository.get` after the service returns, so the response renders the
  committed metadata and timestamps through the same fail-closed mapping
  (`to_snapshot`) the list uses.
- **Delete is idempotent by contract**: the repository already reports
  whether a row was removed, so `DELETE` answers `removed: true`
  (`status: "deleted"`) or `removed: false` (`status: "absent"`) with 200
  in both cases; an unknown provider still fails closed with 404. This
  matches the canonical store requirement that deletion reports absence,
  and keeps dashboard retries harmless.
- **Audit events follow the accounts surface**:
  `AuditService.log_async` with `AuditActor.from_principal`, a
  `provider_account` target of `"{provider}:{account_key}"`, and
  identity/lifecycle details only. The redaction filter in the audit
  service stays the second line of defense.
- **Schemas live inside the module** (`schemas.py`): request models carry
  the credential values only as write-only input fields with bounded
  lengths; response models have no credential field at all.

- **State transitions are one explicit route over the frozen graph**:
  `POST /api/provider-accounts/{provider}/{account_key}/state` accepts a
  target state only (the request schema has no credential field, so no
  token can arrive), keeps same-state requests idempotent no-ops because
  the declared graph declares no self-loops, reuses the existing
  `ProviderStateTransitionError` -> `provider_state_transition_invalid`
  (409) mapping, and writes through a state-only repository method
  (`ProviderAccountRepository.set_state`) that resolves the provider
  fail-closed, answers `None` for a missing row (the route maps it to
  `provider_account_not_found` 404), commits and refreshes, and touches
  only the state column. The `provider_account_state_changed` audit event
  carries the previous and target states only.

## Risks

- A 422 from payload validation could echo field values: the app-wide
  dashboard validation handler answers a generic `validation_error`
  envelope and logs only pydantic's message text, never the input -- the
  integration tests pin this.
- Route addition could silently drop a gate: the existing dashboard
  route-permission matrix test walks the live app and fails on any
  `/api/` route without a session gate or a write-class gate on
  mutations.

## Non-goals

OAuth flows, provider clients, routing/selection integration, activation
programs, backup/restore, frontend.
