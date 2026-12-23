## 1. Regression and implementation

- [x] 1.1 Prove `next` completes a signed-in device flow without native submit or raw Return.
- [x] 1.2 Extend device-code text controls only; preserve failure when no safe control exists.
- [x] 1.3 Log only safe form shape on submit failure: button labels, input types and filled flags without values, URL or credentials.
- [x] 1.4 Insert xAI values through CDP `Input.insertText` after semantic focus and verify the agent route never returns the typed value.
- [x] 1.5 Bound Cloudflare handling to three captcha clicks before owner help without another password submission.
- [x] 1.6 Locate Turnstile through CDP across closed shadow roots and remove the stale-coordinate fallback.
- [x] 1.7 Recognize failed Cloudflare verification without another credential submission.
- [x] 1.8 Add optional YesCaptcha solving, secret-safe browser environment propagation and bounded client timeout.
- [x] 1.9 Manage the key through encrypted autologin settings and the existing Russian settings panel.
- [x] 1.10 Use the allowlisted OpenAI sign-in origin as well as the xAI origin for YesCaptcha.

## 2. Verification and delivery

- [x] 2.1 Run focused Grok/autologin tests, lint, type and strict OpenSpec validation.
- [ ] 2.2 Publish the revision, deploy it and run live record 38 through OAuth and catalog synchronization without exceeding the failure budget.
