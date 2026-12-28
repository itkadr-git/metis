# Connection methods and the password queue

See [the console contract](spec.md) and [provider onboarding](../account-providers/spec.md). The sign-in console is the entry point operators already use to add subscriptions. A personal key is accepted through the same provider form as the accounts page; it never becomes a password-batch job.

For example, selecting Cursor replaces the batch and browser queue controls with an individual connection form. The default action starts [browser approval](../cursor-auth-usage/spec.md); the operator opens Cursor's confirmation page, then returns to Metis for the result. A separate action accepts an existing personal key. Other providers’ screens, phone settings and queue actions return when switching back to a queue-based service. Switching back clears the personal key. A failed verification can be corrected in the masked field. A successful usage snapshot identifies the connected account; model setup and client permissions remain separate.
