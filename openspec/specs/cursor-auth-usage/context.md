# Personal access and billing facts

See [the client contract](spec.md) and [account binding](../account-providers/spec.md). [Cursor's user endpoint](https://cursor.com/docs/cloud-agent/api/endpoints) distinguishes personal owners by numeric `userId`. A service credential without that field cannot establish which person's plan will be used. The [SDK documentation](https://cursor.com/docs/sdk/typescript) distinguishes user-plan and team billing.

Example: user 42 rotating a personal credential keeps the same owner even after an email change. Key names, display text and the shape of an access token are unsuitable identity sources. A missing owner or a failed usage proof halts onboarding. The numeric snapshot describes one period, not the cost or availability of a future request.
