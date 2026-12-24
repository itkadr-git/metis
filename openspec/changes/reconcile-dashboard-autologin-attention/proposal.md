# Reconcile dashboard autologin attention counts

The main dashboard shows pool `reauth_required` accounts, while the autologin console classifies every record by its browser-attempt state. On production these are 12 and 66 respectively, and the dashboard gives no shared total with which to reconcile them.

Compute autologin needs-action and error counts on the backend using the same state precedence as the console. Expose their sum in the dashboard pool summary beside the existing reauthentication and scheduler counters, without changing automatic scheduling or treating working accounts as failed.
