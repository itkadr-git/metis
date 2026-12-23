## Why

An autologin browser can reach an unexpected or blank tab after the original navigation has disappeared from the current CDP history. The existing attempt state then shows only `unknown_screen`, without retaining which navigation was actually accepted. Operators need a minimal safe audit trail to diagnose that transition on the next attempt.

## What Changes

- Log every accepted browser `/goto` after the agent confirms it.
- Include only the internal browser client hostname and target hostname.
- Never log the target path, query, fragment, credentials, device code, token, page text, or form values.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: extend the existing no-secret-disclosure requirement to navigation audit logging.

## Impact

- `app/modules/autologin/local/browser.py`
- `tests/unit/test_autologin_browser.py`
- One focused OpenSpec change.
