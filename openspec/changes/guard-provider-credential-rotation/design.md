## Design

The pool accepts the result of an authorized refresh and uses the selected lease's provider, account, ciphertext and last refresh as compare-and-set guards. The repository updates only the access and optional rotated refresh ciphertext, expiry and refresh timestamp. A failed guard returns no replacement lease. No network request or routing change is part of this seam.

Gemini Code Assist remains unwired: Google's [Gemini CLI FAQ](https://geminicli.com/docs/faq/) identifies Vertex AI and Google AI Studio as the supported third-party paths and explicitly disallows reusing CLI OAuth for backend access. Google's [transition announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/) separately ends consumer serving on that channel. Supported inference credentials and a project/model contract are required for a subsequent serving change.
