# Local provider selection

The provider on a local record determines its sign-in implementation. Only a missing provider field denotes the pre-provider ChatGPT format. The Codex reauthentication planner and legacy migration match OpenAI records only, even when another provider has the same email or a stale marker. The generic registry can also contain records that belong to a different build; see [subscription release scope](../subscription-release-scope/spec.md).

Before importing a batch, the internal client checks matching records for provider conflicts. A conflict rejects the request before processing any lines or accompanying SMS links. Its error identifies the line and supported provider names without including the login, raw registry values or private input. Validation errors on individual malformed lines retain the existing line-by-line handling.
