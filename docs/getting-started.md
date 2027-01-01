# Getting Started

codex-lb runs with zero configuration — every setting has a working default, and Docker vs. host paths are auto-detected.

## Quick Start

```bash
# Docker (recommended)
docker volume create codex-lb-data
docker run -d --name codex-lb \
  -p 2455:2455 -p 1455:1455 \
  -v codex-lb-data:/var/lib/codex-lb \
  ghcr.io/soju06/codex-lb:latest

# or uvx
uvx codex-lb

# or Nix
nix run github:Soju06/codex-lb
```

Open [localhost:2455](http://localhost:2455) → Add account → Done.

Next: point your coding agent at codex-lb — see [Client Setup](client-setup.md).

## Metis workspace

On desktop, **Collapse sidebar** makes more room for tables. **Move navigation to top** in the header switches to a horizontal menu. Use the same control to restore the sidebar. The browser remembers this choice when local storage is available. On a phone, use **Open menu** and scroll to the language selector to choose **Русский**. Press Escape or select a page to close the drawer.

For automatic sign-in, choose **Accounts → Add account → Automatic sign-in** (in Russian: **Учётные записи → Добавить учётную запись → Автоматический вход**). The number on the Accounts link shows available reset credits. The dashboard lists active accounts and accounts available for requests separately.

The [sign-in breakdown](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-relogin/spec.md#requirement-pool-snapshots-identify-automatic-sign-in-coverage) divides accounts requiring reauthentication into ready, pending, stopped and missing credentials. Switching between 1, 7 and 30 days changes traffic and spending. The [current pool counts](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-relogin/spec.md#requirement-dashboard-ranges-share-one-sign-in-measurement) update together at the next refresh. In external connector mode, check the connector for details. If Metis cannot read local sign-in state, the overview keeps the account and routing counts and retries the read at the next refresh. For an incomplete breakdown, open **Automatic sign-in** to check the records. **Sign-in credentials missing** counts accounts the internal planner checked and could not match to complete credentials.

Under **Automatic sign-in stopped**, the [overview](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-relogin/spec.md#requirement-current-automatic-sign-in-stops-have-a-reconciled-breakdown) breaks down current stops by reason. In automatic sign-in, choose **Stopped during reauthentication** to see matching [records and their last outcome](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-console/spec.md#requirement-sign-in-outcomes-distinguish-previous-attempts-from-current-recovery). Old attempts on active accounts are labelled as previous attempts. A missing reason means the stop was recorded without a diagnosis. Unmatched or ambiguous accounts cannot be targeted through the console.

Open **Email code needed** in the overview or **Email code** in automatic sign-in to see current email challenges. If a browser is still waiting, choose **Stop waiting**. Select **Verify with OpenAI**, check the account address, and choose **Start sign-in**. Enter the fresh code on the provider's page. To remove an account instead, choose **Remove from pool** and confirm the address. Cancelling returns to the group. Opening the group keeps routing intact.

To [remove selected accounts from the pool](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-deletion/spec.md#requirement-operators-review-selected-pool-accounts-before-removal), check individual rows in **Accounts** or narrow the list first and choose **Select filtered**. **Clear selection** unchecks all rows. Choose **Review removal**, check the count, identities and statuses, then **Remove from pool**. The **Email code** group also supports selection for eligible, inactive attempts. The result lists removals, skipped entries and unconfirmed requests. Refresh before deciding whether to repeat an unconfirmed operation. Removing a pool entry deletes its stored pool credentials and retains chat history, the sign-in record and the external provider account.

On **Accounts**, use the [provider selector](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-accounts-exposes-provider-navigation-and-saved-counts) above the list. **All** searches both ChatGPT / Codex and the provider accounts visible to your session. Counts describe saved records, independently of search, access to models or current quotas. A dash means a count is unavailable. Use **Retry** after a failed read. A lock marks a provider where you can review saved entries but cannot add accounts in the current session. A link such as `/accounts?provider=gemini` restores that view. Search text stays in memory. Changing provider clears checked rows.

Choose **Needs attention** on **Accounts** to see [current issues](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-current-provider-issues-open-the-matching-account-records) for the selected provider. Each row counts once in the total. For example, an account needing sign-in with an expired subscription appears in both filters. Choose a reason to clear earlier filters and checked rows, then search within that group. Use **Clear issue filter** to return. You can bookmark `/accounts?provider=codex&issue=reauth`. The overview links to the latest list, so an issue resolved since the overview was collected can open an empty list. The subscription filter uses UTC and includes the last day as valid.

**Settings → Advanced settings → Background jobs → Auth Guardian** controls [Grok renewal](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/grok-auth/spec.md#requirement-auth-guardian-renews-expired-managed-grok-access). With leader election enabled, an active account with a previously confirmed catalog can renew expired access using the existing authorization. Allow one check cycle (normally about a minute) and inspect the account row. If access returned but the catalog is unavailable, use the row's catalog review. The previous API key assignments apply again as soon as the models are confirmed.

In the overview, **[Grok: renewing access](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/grok-auth/spec.md#requirement-grok-setup-distinguishes-renewal-progress-from-manual-sign-in)** and **Grok: waiting to retry** open the corresponding accounts. Check the earliest retry time in your local time zone. Choose **Refresh Grok status** to read the latest result. If the time has passed, check that Auth Guardian and the managed source are enabled. A resolved group may be empty; choose **Clear issue filter** to see all saved rows.

**[Grok quotas](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/grok-model-source/spec.md#requirement-operators-can-distinguish-weekly-and-monthly-grok-quota-observations)** shows administrators up to three recent observations. Choose **All Grok accounts** and match the short reference to inspect a subscription. Check **Remaining**, **Period end** and **Checked** separately for each window. A date without a time stays on the reported day. A timestamp appears in local time. The end of a period is not a guaranteed reset. **Last saved value** marks older evidence; **No data** means usage is unknown. A plan change stays visible until the next successful monthly check. Opening these views reads saved observations without sending requests to Grok.

If the overview shows **Grok reauthentication required**, select that link, review the affected rows, then choose **Sign in with device (Grok)** when appropriate. An active account can need a new sign-in after its access expires, even if its previous catalog check succeeded. Verify the models in the provider row after signing in. The next [pool overview](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/frontend-architecture/spec.md#requirement-pool-attention-shows-the-recovery-action-for-each-account-group) counts each affected Grok account once.

If **[Grok models without a supporting account](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/grok-model-source/spec.md#requirement-operators-can-identify-grok-models-without-account-support)** appears, choose **Review Grok accounts**. Check for paused accounts and expired access. Resume the intended account or sign in if necessary, then review its catalog. Check the next overview for the affected public names. If a model is missing for just one client, check the key’s source assignment and model permissions.

The [ChatGPT / Codex pool](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/frontend-architecture/spec.md#requirement-operators-can-inspect-current-codex-eligibility-groups) includes active accounts and eligible sessions awaiting sign-in in **Eligible for routing**. For example, 184 active plus 11 such sessions gives 195 eligible out of 224, leaving 29 unavailable. Model support, key permissions and quota can narrow that set for a particular request. Select a positive count to inspect the latest matching Codex rows. **Clear availability filter** returns to the full Codex list. **All** also includes visible provider accounts.

Expand **Automatic sign-in records** to see how prior attempts relate to current account status. A usable session can keep serving requests while its account needs reauthentication. See [email recovery](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-console/spec.md#requirement-operators-decide-each-email-code-recovery), [pool counts](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/autologin-relogin/spec.md#requirement-pool-status-distinguishes-routing-and-sign-in-records) and [workspace navigation](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/frontend-architecture/spec.md#requirement-operators-can-choose-a-responsive-metis-workspace).

## Remote setup (bootstrap token)

When accessing the dashboard remotely for the first time, a bootstrap token is required to set the initial password.

**Auto-generated (default):** On first startup (no password configured), the server generates a one-time token and prints it to logs:

```bash
docker logs codex-lb
# ============================================
#   Dashboard bootstrap token (first-run):
#   <token>
# ============================================
```

Open the dashboard → enter the token + new password → done. The token is shared across replicas and remains valid until a password is set. In multi-replica setups, replicas must share the same encryption key (the Helm chart default) for restart recovery to work — see [Kubernetes deployment](deployment/kubernetes.md).

**Manual token:** To use a fixed token instead, set the env var before starting:

```bash
docker run -d --name codex-lb \
  -e CODEX_LB_DASHBOARD_BOOTSTRAP_TOKEN=your-secret-token \
  -p 2455:2455 -p 1455:1455 \
  -v codex-lb-data:/var/lib/codex-lb \
  ghcr.io/soju06/codex-lb:latest
```

**Local access** (localhost) bypasses bootstrap entirely — no token needed.

Running behind a reverse proxy or exposing codex-lb to other machines? See [Remote Access](deployment/remote.md) and [Authentication](authentication.md).

---

*Spec: [deployment-installation](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/deployment-installation)*
