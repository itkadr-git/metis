## Why

Metis can onboard Gemini accounts through the Gemini CLI OAuth grant, but cannot use those subscriptions for model requests. The Gemini CLI uses the Cloud Code `v1internal` Code Assist protocol, whose account setup, request envelope and wrapped responses differ from both the API-key Gemini endpoint and Antigravity.

## What Changes

- Add a credential-safe Gemini Code Assist transport for account discovery, onboarding, non-streaming generation and SSE streaming.
- Connect Gemini provider accounts to the existing provider serving pool, model-source dispatch, health settlement and Google token rotation.
- Translate supported Responses history, instructions, text/image parts and function tools without flattening them into one prompt.
- Add `gemini_subscription` sources with reserved public `gemini/<slug>` ids, mandatory upstream mappings, dashboard configuration and catalog projections.
- Verify real Gemini sign-in, project/tier discovery, streaming and non-streaming responses through production after deployment.

## Capabilities

### New Capabilities

- `gemini-serving`: Gemini CLI subscription account setup, native Code Assist transport and Responses serving integration.
