# Personal access and billing facts

See [the client contract](spec.md) and [account binding](../account-providers/spec.md). [Cursor's user endpoint](https://cursor.com/docs/cloud-agent/api/endpoints) distinguishes personal owners by numeric `userId`. A service credential without that field cannot establish which person's plan will be used. The [SDK documentation](https://cursor.com/docs/sdk/typescript) distinguishes user-plan and team billing.

Example: user 42 rotating a personal credential keeps the same owner even after an email change. Key names, display text and the shape of an access token are unsuitable identity sources. A missing owner or a failed usage proof halts onboarding. The numeric snapshot describes one period, not the cost or availability of a future request.

## Browser approval

The server runs the [official SDK login](https://cursor.com/docs/sdk/typescript#cursorauth) in a short-lived process with its credential store disabled. The operator confirms on Cursor's site; no inbound callback or password collection is required. Cursor mints a personal key which the owner can revoke under API Keys. Metis passes it through the same owner check, exchange, period proof and inventory read as manual import. Only the encrypted exchanged grant is retained as a credential.

## Model discovery

The SDK uses the personal key for `GET /v1/models`, even after token exchange. Metis reads `items` while that key is still in memory. An invalid inventory, more than 512 entries or a response over 256 KiB fails discovery. The 64 KiB limit for authentication and usage is independent.

For example, an entry `alpha` with optional variants supplies only `alpha` to the string-based Agent transport. A Max-only or default-Max entry is omitted. This inventory is the provider's listing at connection time; actual model access and charges require a real request.

The initiator's dashboard session owns the operation. For local or header-based sign-in without a session cookie, a short-lived, HTTP-only browser marker supplements the principal. Pending attempts expire after three minutes, or on restart. A failed or expired attempt requires an explicit new start. A deployment lacking the SDK helper can use the manual connection option.
