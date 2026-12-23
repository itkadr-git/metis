## Why

After correct credentials, TOTP, and device-code entry, a live production attempt reached `auth.openai.com/deviceauth/callback` with `Signed in to Codex`. The classifier covered the main `/codex/device` path, but not this callback without form inputs, so a successful authorization became `unknown_screen` instead of waiting for token completion.

## What Changes

- Treat the existing `/deviceauth/callback` path as part of the device authorization screens.
- Recognize its existing success text as `device_done`, which drives the existing `await_token` action.
- Preserve error handling by requiring the existing success text for this path.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: recognize the successful Codex device callback.

## Impact

- `app/modules/autologin/local/screens.py`
- `tests/unit/test_autologin_screens.py`
- Focused OpenSpec delta and live acceptance of the current production attempt.
