# GitHub Copilot automatic sign-in

The internal autologin console can authorize GitHub Copilot accounts from stored credentials. The operator does not copy a device code into another browser.

## Add an account

1. Open **Accounts → Add account → Automatic sign-in**.
2. Set **Sign-in provider** to **GitHub Copilot**.
3. Enter one account per line as `email:password` or `email:password:TOTP secret`.
4. Select **Add to sign-in queue**.

ChatGPT remains the default provider and keeps its required-TOTP format. Custom field separators also work for Copilot when a password contains the default separator. An email already assigned to another provider is rejected instead of changing that record implicitly.

## What the worker does

The worker starts a GitHub device authorization, opens the GitHub device page in the supervised Chromium window, enters the credentials and device code, and confirms the authorization. An existing GitHub browser profile can skip credential entry. TOTP comes from the stored secret; if no secret is available, the console asks the operator for the current two-factor code through the existing code inbox.

A rendered wrong-password response stops the attempt and sets the record's halt flag, preventing automatic lockout retries. Correct the credentials before retrying. Unknown pages leave the browser open for operator assistance. An account can be cancelled or deleted from the same console.

After the Copilot session exchange proves access, only the durable GitHub token is persisted in the encrypted provider-account store. The short-lived Copilot session token is proof-only. Repeating sign-in for the same autologin record updates its linked provider account rather than creating another row.

## Deployment and network boundary

Automatic sign-in requires the internal autologin backend, a pinned login-browser image, and its private Docker network. Copilot attempts allow HTTPS navigation only to `github.com` and its subdomains in both the browser client and container (`RB_ALLOWED_HOSTS=github.com`, with `RB_ALLOW_ANY=0`). The login browser publishes no host port.

The normative behavior is defined by the [copilot-autologin capability](https://github.com/itkadr-git/metis/tree/main/openspec/specs/copilot-autologin).
