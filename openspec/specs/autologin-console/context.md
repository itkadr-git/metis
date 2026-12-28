# Connection methods and the password queue

## Email verification

The [email-code group](spec.md#requirement-operators-decide-each-email-code-recovery) joins the current Codex pool and local sign-in records. A saved account ID takes precedence. An unowned record is matched only when both sides have a unique normalized email and no other record already owns the account. A record with ambiguous ownership stays in the console for investigation.

For example, a previously parked record linked to an active account still contributes to the console history but offers no email recovery action. A current sign-in warning linked to a parked email step opens a targeted OAuth dialog. The operator enters a fresh code with OpenAI. The normal account removal dialog requires a separate confirmation and keeps the history-deletion option off for this group.

The sign-in console still needs the local account list to validate recovery targets. The underlying detail view can select a different account by default. Its live credit query can refresh provider credentials, so it only runs when the operator returns to Accounts.

See [the console contract](spec.md) and [provider onboarding](../account-providers/spec.md). The sign-in console is the entry point operators already use to add subscriptions. A personal key is accepted through the same provider form as the accounts page; it never becomes a password-batch job.

For example, selecting Cursor replaces the batch and browser queue controls with an individual connection form. The default action starts [browser approval](../cursor-auth-usage/spec.md); the operator opens Cursor's confirmation page, then returns to Metis for the result. A separate action accepts an existing personal key. Other providers’ screens, phone settings and queue actions return when switching back to a queue-based service. Switching back clears the personal key. A failed verification can be corrected in the masked field. A successful usage snapshot identifies the connected account; model setup and client permissions remain separate.
