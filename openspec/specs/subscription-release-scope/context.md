# Subscription release scope

The shared provider registry describes persisted identities across deployments. This build can operate local OpenAI and Grok profiles. The generic provider table is independent of the executable sign-in queue. Keeping a stored identity, activation or model-source assignment does not register a model for serving.

The local records API, queue positions and worker selection use the supported subset. The underlying registry and deferred queue entries are retained so a subsequent build can still recognize them. A fresh lease from another running attempt still reserves its slot. Only legacy records with an absent provider field inherit OpenAI's profile. An explicit null, invalid or unrecognized value is never an implicit OpenAI identity.

Verify upgrades with an isolated pre-upgrade SQLite backup, compare stored rows and assignments, check foreign keys and integrity, then restore to a separate path. A live rollback requires the matching pre-upgrade database and private storage. See `tests/integration/test_subscription_release_upgrade.py` and `tests/integration/test_subscription_release_scope.py`.

## Antigravity A01 — execution decision (2026-12-29)

**Status for 1.29 and 1.32:** the requested shared model route is blocked. The [release boundary](spec.md#requirement-the-isolated-build-exposes-only-released-subscription-connectors) stays in force. A02–A05 are on hold pending explicit product-owner approval of an agent workflow or evidence of a separate contract permitting the requested use. Live acceptance is outstanding. No account, project entitlement or spending authority for this deployment has been verified.

[Google's additional terms, §6](https://antigravity.google/terms/) and [FAQ](https://antigravity.google/docs/faq/) prohibit using individual Antigravity credentials outside the official runtime, turning its harness into a raw model proxy, or pooling individual entitlements across users. For business or Cloud access, check the applicable administrator agreement. [Enterprise pooled quota](https://antigravity.google/docs/enterprise/) is a licensing and billing option; the organization still needs to establish the permitted integration and assigned users. The [separate Ultra pilot](https://aistudio.google.com/docs/google-ai-plan-in-other-apps.md) lists eligible third-party apps through 2027-01-09. Metis, Landman and Kimi Code are absent from that list.

### Proposed option for owner review

- **Client and execution:** an explicit “Run Antigravity task” action in Landman, with Metis acting as the [ACP client](https://antigravity.google/docs/ide/extensions/acp/) for an isolated, unmodified `agy acp` process. The official runtime owns sign-in, model selection, tools and the execution loop. The `acp` entry points inspected in Landman 2.10.0-rc.20 and Kimi Code `d8710445fc` both start servers; this proposal requires a client implementation.
- **Pilot task:** the signed-in user submits a text instruction and a selected, non-confidential sample file. Review a small change, show progress and the proposed diff, request permission for an edit and return a scoped result file. Bind task, session, workspace, approvals and artifacts to the same initiating user. Reconnect by task ID and resume only a supported session. A second prompt during a running ACP turn can steer it; reconnecting should never resend the prompt.
- **Access and cost:** verify the user's eligible region, assigned plan, model, quota and data policy in the official runtime. Use [included quota](https://antigravity.google/docs/plans/) with credit overages off for the proposed pilot. Paid overages, partner models or an API billing project require separate approval. Login, account activation and promotional status are independent of execution rights.

### Alternatives and acceptance evidence

[Headless CLI](https://antigravity.google/docs/cli/headless/) can skip an action needing approval and still exit successfully, making it unsuitable for the interactive approval test. The [Python SDK](https://antigravity.google/docs/sdk/authentication/) offers API, enterprise and local model backends. The [managed Antigravity agent](https://aistudio.google.com/docs/antigravity-agent.md#availability-and-pricing) uses the Gemini Interactions API and a hosted sandbox. It accepts text and images, supports streaming and cancellation, and has project-specific free limits or token and tool charges. Background execution requires storage. The token cap is checked between steps and is not a hard spend ceiling.

For live acceptance, record the client and runtime versions, approved owner and billing mode, opaque task ID, ordered events, permission decision, verified output and usage source. Exercise cancellation, reconnect without duplicate work, expiry and cross-user denial. Reconcile an unknown outcome before retrying; count one terminal result and one settlement per task. Check that disabling Antigravity leaves existing Codex and Gemini conversations usable.

Offline controls: `tests/integration/test_gemini_project_source.py` checks that even matching account, project and model observations plus both local Antigravity activations cannot substitute for Gemini confirmation. `tests/integration/test_provider_existing_rows.py` compares the original rows with both filtered and unfiltered views. These checks cover isolation only.

## Copilot P01 — user-scoped SDK execution decision (2026-12-30)

The active 1.30 work uses the [official GitHub OAuth flow](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/github-oauth) and Copilot SDK, with one user identity and token per session. The [multi-user boundary](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/multi-tenancy) requires `mode: "empty"`, an explicit tool allowlist, application-owned session IDs and ownership checks before resume or deletion. There is no shared service token, ambient CLI tool set or generic model pool.

Each execution runs on the authenticated user's Copilot subscription. Verify the GitHub user, required organization membership and current quota before creating or resuming a session. Administrative installation tokens, BYOK and paid overages are outside the pilot. [Usage and billing](https://docs.github.com/en/copilot/how-tos/copilot-sdk/features/usage-and-billing) data comes from the user's models, quota and session metrics; `assistant.usage.cost` is a multiplier, not a dollar amount.

The current release route boundary remains until OAuth onboarding is implemented and reviewed. Live acceptance must separately establish the organization, member licenses, permitted models, tool policy and disabled paid overages. Provider accounts gain a nullable dashboard owner first; ownerless historical rows do not authorize a user session.
