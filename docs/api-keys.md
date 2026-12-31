# API Key Authentication

API key auth is **disabled by default**. In that mode, only local requests to the protected proxy routes can
proceed without a key; non-local requests are rejected until proxy authentication is configured. Enable it in
**Settings → API Key Auth** on the dashboard when clients connect remotely or through Docker, VM, or container
networking that appears non-local to the service.

When enabled, clients must pass a valid API key as a Bearer token:

```
Authorization: Bearer sk-clb-...
```

When keys are optional, clients that already have access may send a Codex-LB key to apply its account assignments and policies. An invalid Codex-LB key returns 401. A key does not change the existing connection requirements while global authentication is off.

## Protected routes

The protected proxy routes covered by this setting are:

- `/v1/*` (except `/v1/usage`, which always requires a valid key)
- `/backend-api/codex/*`
- `/backend-api/transcribe`

## Creating keys

Dashboard → API Keys → Create. The full key is shown **only once** at creation. Keys support optional expiration, model restrictions, and windowed rate limits for tokens, cost, or credits.

Keys can also be scoped to specific accounts, so a key draws quota only from the accounts assigned to it:

![API keys with assigned accounts](screenshots/apis-assigned-accounts.jpg)

## Assigning subscription sources

In **APIs → Actions → Edit**, select the Cursor or managed Grok source under **Assigned model sources**. If the key should keep access to other model sources, include those in the selection. Review the change and save. Selecting **All models** alone does not grant access to either subscription.

Connect Cursor from **Accounts → Add account → Automatic login → Cursor**. Approve on Cursor's site or use the manual personal-key option. Metis reads the [owner's base model inventory](../openspec/specs/cursor-auth-usage/spec.md) during connection. A failed catalog read leaves the previous connection intact. Reconnect older accounts without observations or when the plan's models change. A successful reconnect preserves a manual pause. If you already manage the source, check its enabled mappings; Metis only populates its own managed source. See [account setup](../openspec/specs/account-providers/spec.md).

The key editor shows configured models. For Cursor, check the key's `GET /v1/models` response for the public `cursor/<slug>` ID. This list requires a current active account that reported the mapped model. Discovery alone does not establish a successful inference or its cost. Use that ID with HTTP `POST /v1/responses` (JSON or streaming). If the key has a model allowlist, include the exact public ID. Clearing the source selection revokes access to Cursor. See [model source routing](../openspec/specs/model-source-routing/spec.md).

### Continuing a Cursor conversation

Send the full `input` on each HTTP request and repeat the instructions and tools you want to use. Append the previous response's `output` items in order. For a `function_call`, run the tool on the client and append one `function_call_output` with the same `call_id` and its result in `output`. You can end the input there or append a new user question. A response ID alone cannot restore the conversation.

Cursor can receive the [initial Run](../openspec/specs/cursor-agent-v1/spec.md#requirement-cursor-http-requests-open-with-one-owned-run) before the first response headers arrive. After a disconnect, check the request journal before sending the last complete transcript as a new request. Reuse any tool result you already obtained, especially for tools with side effects. See [Cursor HTTP turns](../openspec/specs/cursor-agent-v1/spec.md#requirement-cursor-http-tool-continuations-preserve-the-caller-transcript).

### Cursor request cost

The request journal shows a calculation at the model source's rates, separate from the provider's bill and the key's limits. A dash means token or price data was incomplete. A known zero is shown as `$0.00`; a positive amount below one millionth of a dollar is shown as `<$0.000001`. When the cached and regular input rates differ, the calculation needs a measured cache count. Editing the rates only affects future requests. See [Cursor request history](../openspec/specs/model-source-routing/spec.md#requirement-cursor-request-history-preserves-source-price-availability).

## Reading cache coverage

Filter **Reports** by key and model. The cache share divides cached input by input across requests with a valid measurement. For example, a 100-token miss, a 300-token full hit and a 600-token request without a counter give **75% cached, 2 of 3 requests measured**. The last request still counts toward traffic. In the [compatible source journal](../openspec/specs/model-source-routing/spec.md#requirement-compatible-source-logs-preserve-cache-observations), `cacheReported: true` distinguishes a measured zero from missing data. Older source rows with an ambiguous zero or full hit stay outside the measured sample. See [report coverage](../openspec/specs/reports/spec.md#requirement-weighted-cache-share-and-coverage).

## Credit limits

A `credits` rule is a local per-key budget based on the [published Codex text-token rates](https://learn.chatgpt.com/docs/pricing#token-rates). It does not debit purchased credits or reproduce the exact remaining allowance of a ChatGPT subscription. The dated supported-model rate card lives in `app/core/usage/credit_pricing.py`; unknown models are not assigned a guessed USD conversion rate.

Admission reserves estimated input and output usage. Settlement charges actual token counts, discounts cached input, and keeps the admitted model and requested tier even if the response uses different labels. Fast/Priority uses 2× the Standard credit rate; supported Ultrafast uses 6×. These are purchased-credit multipliers, not included-subscription multipliers. Flex and other unpriced tiers are refused when a credit rule applies. Use a supported model/tier or another limit type for such requests.

If a client disconnects while a response is finishing, [HTTP bridge cleanup](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/responses-api-compat/spec.md#requirement-overlapping-bridge-cleanup-shares-the-api-key-release) releases that request's local reservation once. Other requests on the same key keep their reservations. If actual usage arrives later, it can still count toward the budget.

Fractions accumulate internally without rounding each request. Existing API fields remain integer whole credits: used credit is rounded down for display, and remaining credit is derived from that display value. A counter can therefore display zero before the first whole credit is consumed. Enforcement uses the precise counter and denies new requests once usage reaches the configured maximum; it does not stop an in-progress response at the exact boundary.

Adding a credit rule without resetting usage reconstructs its current window from that key's non-warmup request logs, including failed requests with reported tokens. Reconstruction uses the logged model and requested tier; an absent requested tier means Standard. Unpriced token-bearing history is rejected instead of treated as free. Editing the maximum preserves existing fractional usage. The existing reset option starts a fresh counter.

**Migration:** pause and drain every application writer before upgrading or downgrading. The migration converts existing credit counters and reservation entries to fractional storage units and adds an internal requested-tier field. Old and new writers cannot share those counters. Finish or release pending credit reservations with the legacy application before upgrading. The upgrade stops before conversion if pending legacy credit reservations remain, since the legacy ledger never saved their admitted pricing tiers. Existing values outside the signed 64-bit conversion range stop the upgrade before mutation. Downgrade restores whole-credit storage and discards fractions accumulated after upgrade.

## Codex-only models in `/v1/models`

Upstream marks some Codex models, such as `gpt-5.3-codex-spark`, as not supported in the API. The backend can
still serve them. "All models" keeps these models out of `/v1/models`. To list one for a client, select it in
the key's model restrictions. The picker labels these models **Not in All models**.

## Reasoning effort policies

A key can either enforce one reasoning effort or allow a selected non-empty set of client-requested efforts.
Leave the allowed-efforts selection empty to keep the existing unrestricted behavior. A request that explicitly
sets an effort outside its key's allowlist receives a `403 reasoning_effort_not_allowed` response. Requests that
omit a reasoning effort continue to use the model or upstream default.

The policy evaluates the effort selected by the client, including supported model aliases such as `-xhigh`.
Each configured effort is distinct: allowing `high` does not allow `xhigh`, and allowing `max` does not allow
`ultra`. The proxy still rewrites an allowed `ultra` request to the upstream wire value `max`.

![API key reasoning-effort policy](screenshots/apis-reasoning-efforts.jpg)

For wiring keys into each client, see [Client Setup](client-setup.md).

---

*Spec: [api-keys](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/api-keys)*

## Compact cleanup failures

If compact settlement and its immediate fallback release both fail, the request reports `usage_settlement_failed`. Its reserved quota remains counted until the existing stale-reservation cleanup releases it; no endless retry task is retained. The cleanup scheduler runs hourly and normally requires six hours without a reservation update, with a 24-hour hard age limit. Recovery can therefore take hours after a storage outage. A process reporting no pending persistence tasks does not prove that all durable reservations were settled.

See the [API-key specification](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/api-keys) for the cleanup contract.
