# Grok device submit fallback

## Why

Two live automatic attempts reached the xAI device-code form and failed as `submit_unavailable`. The focused form has no native submit control, and the only text fallback is `continue`, while the current flow can expose `next` or `submit`. A blind Return is explicitly forbidden because it can submit the wrong stage.

## What Changes

- Insert the device user code through CDP `Input.insertText` after the existing semantic focus, avoiding the unreliable window-keyboard path for xAI.
- Normalize the device user code to the form's alphanumeric value without hyphens before typing.
- Extend only the device-code text-submit fallbacks with `next`, `submit`, and their confirmation variants.
- Locate the Turnstile iframe through CDP, including closed shadow roots, click its real coordinates and report failure without stale fallback coordinates; allow at most three attempts before owner help and never retype the password.
- Keep `Verification failed` in the captcha path so the combined form cannot submit Login again while Cloudflare still requires verification.
- Add optional YesCaptcha `TurnstileTaskProxyless` support using the live sitekey; inject the solution before Login, with no secret values in action results or logs.
- Manage the key through the existing encrypted autologin settings API and panel, then use it only during browser creation.
- Use the current allowlisted sign-in origin for both xAI and OpenAI Turnstile tasks.
- Preserve the native form submit attempt and the prohibition on raw Return.
- Record safe form diagnostics on failure: button labels, input types and filled flags only, never values, URL or credentials.
- Add a regression that completes a signed-in device flow through `next` and another proving unavailable controls still fail without Return.

## Capabilities

### Modified Capabilities

- `grok-autologin`: safe device-code submit controls for the current xAI form.

## Impact

One driver fallback table, focused unit tests and OpenSpec. No API, credential or lifecycle changes.
