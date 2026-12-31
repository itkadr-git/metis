# GitHub Copilot onboarding

Metis supports user-bound GitHub device onboarding and owner-scoped Copilot SDK sessions. Onboarding verifies the GitHub user and required organization. Model work uses the owner's individual grant and quota.

## Configure the connector

Create a GitHub OAuth App or GitHub App that supports device flow. Configure the deployment through the existing dashboard administrator with `security:write`:

1. Read `GET /api/provider-accounts/copilot/auth/config` to inspect the current non-secret configuration.
2. Write `PUT /api/provider-accounts/copilot/auth/config` with `{"clientId":"<OAuth client ID>","requiredOrganization":"<GitHub organization>"}`.
3. Keep paid overages disabled. Verify each member's Copilot subscription, organization policy and permitted models before live use.

Changing the connector invalidates pending flows and writes an audit event without client, organization or credential values. Existing owner-bound accounts are not rewritten.

## Complete device onboarding

1. Call `POST /api/provider-accounts/copilot/auth/start` with an empty body. The response contains the verification URL, user code, interval and an opaque flow ID.
2. Ask the user to authorize the displayed code in their own GitHub account and required organization.
3. Call `POST /api/provider-accounts/copilot/auth/poll` with `{"flowId":"<flow ID>"}` after the indicated interval. `slow_down` widens the next interval by five seconds; transport failures remain retryable.
4. Read `GET /api/provider-accounts/copilot/auth/status?flowId=<flow ID>` for the stored outcome. A successful response contains only safe account facts. The device code and tokens never appear in responses, logs or audit details.
5. Use `POST /api/provider-accounts/copilot/auth/cancel` to cancel a pending flow. Another dashboard user receives the same not-found result as for an unknown flow.

The stored account is derived from the verified numeric GitHub user ID and carries the GitHub subject, organization and dashboard owner. The same GitHub identity cannot be claimed by another dashboard user. Reauthentication by the same owner preserves the account lifecycle.

The [Copilot SDK execution boundary](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/subscription-release-scope/context.md#copilot-p01-user-scoped-sdk-execution-decision-2026-12-30) remains a separate decision. Onboarding alone does not create an SDK client, session or model request. See the official [GitHub OAuth](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/github-oauth) and [multi-user](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/multi-tenancy) guidance.

## Use an owner-scoped session

1. Call `POST /api/provider-accounts/copilot/sessions` with `{"accountKey":"<stored account key>","model":"<public model ID>"}`. This creates a durable session owned by the current dashboard user.
2. Send the first turn to `POST /api/provider-accounts/copilot/sessions/{sessionId}/turns` with `{"prompt":"<text>"}`. Later turns resume the same session and return its current turn count.
3. Read public model IDs through `GET /api/provider-accounts/copilot/models?accountKey=<stored account key>`. Each catalog uses that account's token.
4. Cancel through `POST /api/provider-accounts/copilot/sessions/{sessionId}/cancel`. Abort and deletion happen once; later turns are refused.

Session creation and resume both register `echo_marker` and explicitly allow only `custom:echo_marker`. No ambient CLI tool, shared runtime token, BYOK or paid overage is enabled. Every operation rechecks ownership, account lifecycle and token expiry before runtime work. Another dashboard user receives safe not-found and cannot resume or cancel the session.

Before create and turn, the adapter calls `account.getQuota` with the current user's GitHub token. Finite exhausted premium-interactions quota is refused, including when the provider would permit paid overage. `copilot_quota_unavailable` reports a quota read failure without creating or resuming model work; it is not treated as exhaustion. The token provider reloads the current grant on every invocation, so revocation stops new work and successful reauthentication uses the rotated token rather than cached ciphertext. See the official [usage and billing](https://docs.github.com/en/copilot/how-tos/copilot-sdk/features/usage-and-billing) guidance.

The SDK requires more than one hour of remaining token lifetime for a session. If Metis returns `409 copilot_access_renewal_required`, repeat device onboarding as the same owner before creating, resuming or cancelling a session. Verify that the new GitHub grant lasts longer than an hour. Usage history remains available during renewal.

## Read owner usage

Call `GET /api/provider-accounts/copilot/usage?accountKey=<stored account key>` to read per-session and aggregate token, cache, premium-request and nano-AIU values owned by the current dashboard user. Another owner receives safe not-found. Revoking model access does not erase this history and reading it performs no SDK call.

After each valid assistant response, the adapter reads `session.usage.getMetrics` and replaces the cumulative session snapshot rather than adding it again. A metrics failure returns the assistant response with `usageError=copilot_usage_unavailable`, preserves the previous snapshot and does not repeat the prompt. Missing values remain null. `premiumRequestCost` is a premium-request multiplier and `totalNanoAiu` uses the SDK's nano-AI units; neither is a dollar amount.

## Handle connection failure

Metis starts a client for each owner operation with CLI auto-login disabled. Catalog clients use the selected owner's GitHub grant. Session clients obtain the grant through the session callback and connect before checking quota. If startup fails, check the installed bundle and runtime directory (`copilot_runtime_unavailable`). A catalog read failure returns `copilot_catalog_unavailable`. If cancellation fails (`copilot_cancel_unavailable`), check the session state in owner usage before retrying. A shutdown failure triggers forced cleanup and preserves the confirmed result. See the [SDK lifecycle contract](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/copilot-session-v1/spec.md#requirement-owner-operations-start-the-authenticated-sdk-client-before-rpc).

A resume failure before prompt submission returns `copilot_resume_unavailable`, leaves the session active and sends no prompt, so a later resume can proceed safely. After prompt submission begins, an SDK exception returns `copilot_turn_unconfirmed`: the adapter attempts abort and deletion independently, marks the session cancelled and never replays that prompt. Later turns are refused and repeated cancellation does not resume the disabled session. Owner usage reports `state=cancelled` and the safe `lastError` without claiming whether the remote turn completed.

## Runtime packaging

Standard and distroless images include the complete Copilot runtime selected by `COPILOT_CLI_PATH=/opt/copilot/copilot`. The build uses the SDK-pinned `python -m copilot download-runtime --in-process` mechanism, including release checksum verification. `COPILOT_SKIP_CLI_DOWNLOAD=1` prevents an unplanned runtime download. Starting the default local runtime requires no network, ambient login or provider token; live model execution still requires the owner-bound account and separate provider acceptance.
