# Usage Reporting

codex-lb records the token counts reported in the terminal Responses API event. It does not retokenize prompts or responses, and it does not estimate hidden reasoning usage.

For direct Codex traffic over HTTP or WebSocket, the reported buckets have these relationships:

- `input_tokens` includes the full input count; cached input is reported as a subset.
- `output_tokens` includes all generated output, including reasoning tokens.
- `reasoning_tokens` is the reported reasoning subset of `output_tokens`.
- Total tokens are `input_tokens + output_tokens`. Do not add cached input or reasoning tokens again.

## Dashboard

The **Request Logs** token cell shows total tokens, with reported cached-input and reasoning counts underneath. Open **Details** to see the exact reported reasoning count and its relationship to output tokens.

The **Reports** page shows the reported reasoning total for the selected date range and filters. Its coverage count states how many requests supplied a reasoning value. The daily breakdown and CSV export include the same reasoning field.

## Compare Codex tool caching

In **Settings**, open the tool comparison next to the cache isolation probe. Review the proposed model, account, maximum calls and estimated input before confirming. A run spends real quota and shares the isolation probe's limit of three runs per hour across operators. The comparison uses the same account and HTTP transport throughout. A changed plan requires a fresh confirmation.

Each of two rounds warms a fresh synthetic prefix, then measures an exact repeat, a reordered schema and an edited schema. The second round reverses their order. The instrument is inert (`tool_choice: none`). The result excludes warmups. **Measured / attempted** shows coverage; the percentage divides the provider's summed cached tokens by summed input over those measured comparisons. For example, 800/1000 and 0/4000 yield 16%. A missing counter leaves a gap in coverage; an explicit zero counts as a measurement.

A stopped run keeps its earlier results. Two comparisons per variant are too few to attribute a change to the schema alone or to make a rollout decision. [Diagnostic contract](https://github.com/itkadr-git/metis/tree/feature/metis-1.31.0/openspec/specs/proxy-runtime-observability).

## Missing Usage

A reported zero remains `0`. A missing value remains unknown and appears as `—` in the daily report or is omitted from request details. codex-lb does not turn missing usage into zero.

Reasoning usage may be missing when the upstream terminal event does not include it, when a stream ends before that event arrives, or for older request-log rows. The dashboard does not backfill those rows. Custom OpenAI-compatible model sources do not currently feed reasoning details into this reporting path.

## Pricing and Missing Costs

codex-lb refreshes OpenAI text-token pricing hourly from models.dev. Compatible LiteLLM data supplies missing tier rates and additional models. Price lookups use the in-memory catalog; an upstream outage falls back to the last successful disk cache and bundled pricing snapshot. These amounts use API-equivalent token prices, not ChatGPT subscription credit multipliers.

When a model's price becomes available, retained subscription requests with missing costs are repaired automatically in small batches. Their dashboard, report, account, and API-key usage aggregates are corrected in the same transaction. Existing costs, including zero, and API-key limit counters are preserved. Requests whose raw logs have already been deleted by retention cannot be reconstructed.

The Codex client-version fallback is also retained across restarts. Bundled prices and the stable Codex version are maintained by a daily update workflow that opens a reviewable PR. Operators do not need an extra API key or configuration setting.

*Spec: [upstream-metadata](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/upstream-metadata)*

---

*Spec: [frontend-architecture](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/frontend-architecture)*

## Redeeming reset credits on every account

When at least one account holds a banked rate-limit reset credit, the Accounts page shows **Redeem all resets (N)** above the account list (operators with account write access only). It opens a confirmation listing each account that will redeem and how many credits it holds; paused, re-authentication-required and deactivated accounts are left out. Confirming redeems the soonest-expiring credit on each listed account, one account at a time, through the same per-account redemption used by the **Reset** button, so every account only ever spends its own credit and credits are never pooled. Each account's result is shown in the dialog, and a failure on one account does not stop the rest. A run never redeems more than one credit per account; run it again to spend the next one. It is never automatic: use the auto-redeem setting for redemption shortly before expiry.

Spec: [rate-limit-reset-credits](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/rate-limit-reset-credits).

## Filtering accounts and sorting quota

Use the plan picker on the Accounts page to narrow the list to a subscription plan. You can combine it with search and the status filter. The browser remembers your last sort selection.

On the Accounts page, use the sort selector to order accounts by status or by remaining 5-hour, weekly, or monthly quota, in either direction. Unknown quota values stay last. Zero means a known exhausted quota. Sorting only affects the displayed list. The default remains **Most reset credits**.

Spec: [frontend-architecture](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/frontend-architecture).
