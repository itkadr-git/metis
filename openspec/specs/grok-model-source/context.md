# Grok model source context

See [requirements](spec.md) and [Grok device authorization](../grok-auth/spec.md).

## Why separate account and source state

A source owns public names, prices and client-key assignments. Discovery is evidence about one credential generation. For example, when A reports `alpha` and B reports `beta`, a request for `grok/beta` can use B only. If B stops reporting `beta`, retaining its model row preserves operator settings but cannot qualify either account to serve it.

## Quota evidence

The [two quota windows](spec.md#requirement-operators-can-distinguish-weekly-and-monthly-grok-quota-observations) describe the last successful checks. For example, 75% weekly usage at 10:00 and 20% monthly usage at 09:00 leave 25% and 80% respectively. If the monthly check failed at 10:00, showing 10:00 on both would misstate how recently the plan and the monthly balance were confirmed.

The snapshot row time dates the successful windows. Only a retained window needs an additional timestamp in the stored JSON. An older partial snapshot may lack it. A newer catalog success without a billing update, a different grant, or an unconfirmed catalog marks the observation as historical. The overview samples the three most recently updated rows once across all timeframes. The short reference matches the account inventory; no totals combine balances across subscriptions.

## Dashboard model coverage

The [pool comparison](spec.md#requirement-operators-can-identify-grok-models-without-account-support) answers a different question from the preview for one account. For example, `grok/local` maps to `alpha` on accounts A and B. Pausing A leaves support on B. If B then loses `alpha` in a successful sync, the next overview lists `grok/local` even if neither account needs sign-in. Resuming A restores support while its grant and observation still match. A failed refresh alone does not erase the last success.

The overview uses the picker’s enabled source selection before client key filters. Its account link opens current rows, which may have changed since collection. A missing field means no measurement is available to this reader; an empty list means no gaps were found. Neither tests inference or remaining quota.

## Initial tool advertisement

The existing model setting `supportsTools` also controls the native catalog's parallel function flag. A new mapping starts enabled for tools only when the catalog explicitly reports `supports_parallel_tool_calls: true` with no conflicting `supports_tool_use` or `supports_tools` value. Duplicate declarations must agree. Serial-only support is insufficient for this combined setting. Later synchronizations preserve the operator's choice, including an explicit disable. This is separate from individual tool selection and permission to use hosted tools.

## Preview an existing account

Use `POST /api/provider-accounts/grok/auth/sync/preview` with `{"accountKey":"example"}` for a read-only comparison. `choose_source` returns candidates sorted by ID. To inspect one, repeat the preview with its `sourceId`. An explicit choice that disappeared returns `source_missing` even if there are no other sources left. Discovery uses only the saved account, never the candidate's endpoint or credentials.

A `ready` plan suggests `create` for a new managed source, `reuse` for a managed source or `adopt` for a selected manual one. It reports `addedModels`, `retainedModels`, `disabledModels` and `unconfirmedModels`. The last group concerns this account only; a different account may support those models. For instance, if an operator maps `grok/local` to `alpha`, observing `alpha` keeps `grok/local` rather than proposing a duplicate. If `grok/alpha` already points elsewhere and `alpha` has no alias, `model_conflict` lists the occupied name. No revision is issued for a conflict.

The revision compares the saved grant generation, latest attempt, source configurations, choice and observed catalog. It grants no permissions. Preview is separate from `/sync`: it records no attempt and changes no routing state, including on an upstream rejection. Regular synchronization remains responsible for publishing a snapshot and processing a rejected grant.

## Confirm the selected source

Send `accountKey`, `sourceId` and `revision` from a ready preview to `POST /api/provider-accounts/grok/auth/sync/apply`. `currentSourceId` identifies the previous owner when present. Choosing a source affects the pool across accounts: existing client keys retain their source IDs, so keys without the new owner will need separate access review. Selecting a source does not copy assignments. A second confirmation from the same preview is stale. After `409 grok_preview_changed` reload the preview before deciding again.

The revision binds the account, grant, latest sync, pool choice, source settings and provider catalog. The gateway rechecks the local part before contacting the provider, then validates the complete revision within a short write transaction. A 401/403 during confirmation invalidates support for that grant. A transient failure preserves the latest successful inventory. Neither failure switches owners. A persistence failure rolls the transaction back.

`provider_model_source_bindings` stores one selected source per provider. An absent binding retains the legacy behavior. A deleted owner leaves a null binding: automatic sync cannot adopt another source until the operator explicitly reviews a new choice. An existing valid binding selects one row even if other rows declare the same public model name.

## Boundaries and recovery

- The catalog request uses the service egress policy and fixed `/v1/models` endpoint. A failed configured route cannot be replaced by a direct request. The client limits the exchange to 15 seconds, 2 MiB and 1024 entries.
- Success replaces only the selected account's inventory. The latest attempt ID prevents slower results overwriting newer ones. The old snapshot remains useful on a transient failure; a rejected or superseded grant cannot contribute support. A pending attempt older than one minute is reported as failed for operator recovery.
- `src_grok_subscription` is the default managed source ID. A reviewed binding takes precedence over that default. Manual or conflicting sources require review. Operators control assignments explicitly; unscoped keys receive `403 model_source_not_assigned`. A valid assignment with no eligible account receives `503 grok_no_active_account` for both [JSON and SSE Responses](../model-source-routing/spec.md).
- Setup issues are retried from the saved account. Model discovery does not verify inference, tariff or charge attribution. Those need separate acceptance with the intended subscription.

## Initial discovery after an upgrade

One leader-owned startup task checks stored Grok accounts after model-registry initialization, independently of the optional Codex-version warm-up. Only an active, unexpired account with no discovery attempt enters the normal bounded synchronization. The call runs in the background and uses the same grant fencing and provisioning as device onboarding; it does not block the listener and is cancelled through the bounded shutdown path. A recorded success or failure prevents another automatic call, so recovery uses the existing account sync or preview/apply controls after correcting credentials, route or source policy. Manual sources, bindings, mappings and key assignments are never selected or rewritten by this initial pass.


## Run a one-shot operator probe

Send `{"accountKey":"example","apiKeyId":"key-id","model":"grok/example","confirmed":true}` to `POST /api/provider-accounts/grok/probe` as a dashboard administrator with write access. A key that enforces a different model cannot be used for this probe. The supplied ID selects a key policy; this action does not reserve usage for that client key. The provider may charge the chosen account for the request.

Precondition failures use the usual dashboard error envelope and an appropriate HTTP status. HTTP 200 carries an attempt report with `success` for a completed response, `incomplete` for an incomplete terminal or `error` with a safe `errorCode` when serving fails. A response ID, when present, is restricted to ASCII letters, digits, hyphens and underscores (up to 128 characters). `billing` is the account's last stored observation, with its own timestamp; the probe does not refresh billing or measure a per-probe charge. Serving can update normal account health (for example cooldown or reauthentication on a classified rejection).
