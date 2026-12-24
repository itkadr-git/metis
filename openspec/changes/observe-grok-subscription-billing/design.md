# Design

## Boundary

The billing client lives at the xAI provider boundary and follows the catalog client's route, direct-egress opt-in, timeout, response-size and credential-redaction rules. It performs no inference call and spends no model quota.

## Persistence

Add one `provider_account_billing_snapshots` row per `(provider_key, account_key)` with a foreign key to the provider account, a normalized JSON payload, observation timestamp and grant timestamp. The payload contains only allowlisted plan, usage, period and balance fields. It never contains access tokens, raw provider bodies, request headers or error prose.

Catalog synchronization owns the write. The repository publishes billing only when the catalog attempt and credential generation are still current. A failed billing refresh leaves the previous snapshot untouched; a successful catalog refresh remains successful when billing is unavailable. Weekly and monthly results merge by domain so one failed window does not erase the other window's last success.

## API

Extend `GrokSourceSetup` with an optional `billing` object. It exposes the normalized plan, usage percentages, monthly cents, period bounds, prepaid/on-demand values, partial-window status and observation time. Existing clients can ignore the additive field. Provider-account and synchronization responses expose the stored snapshot; catalog preview remains read-only and does not start billing discovery.
