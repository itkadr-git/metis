## Why

A live Antigravity callback in Chromium history carried valid `code` and `state` fields plus Google's standard `iss` metadata. The strict callback allowlist omitted `iss`, so `code_not_found` was reported even though the authorization completed.

## What Changes

- Accept `iss` as non-secret OAuth callback metadata in both history matching and strict parsing.
- Keep the pinned localhost callback, code/state shapes, duplicate rejection, token-parameter exclusion, and state verification unchanged.

## Capabilities

### Modified Capabilities

- `antigravity-autologin`: allow the standard Google issuer field without weakening callback validation.

## Impact

- `app/modules/autologin/local/browser.py`
- `tests/unit/test_autologin_browser.py`
- Focused OpenSpec delta and live continuation of the existing callback.
