# CAPTCHA click false fallback

## Why

A live OpenAI sign-in reached Cloudflare and the browser agent returned `ok=false` for the native captcha action. The shared client only used measured coordinates when the endpoint was missing, so the automatic attempt stopped even though the checkbox remained clickable.

## What Changes

- Use the supplied measured click coordinates when the native captcha endpoint either is unavailable or returns `false`.
- Preserve native success and propagate transport or protocol failures without turning them into clicks.
- Add a regression for a rejected native action followed by a coordinate click.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: browser control recovers from a rejected native CAPTCHA action without changing attempt ownership or retry gates.

## Impact

One browser-client fallback and its focused unit test. No API, credential, scheduler or lifecycle changes.
