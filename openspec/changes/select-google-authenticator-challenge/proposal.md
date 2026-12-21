## Why

A live Gemini sign-in reached Google's `2-Step Verification` method-selection page with no input fields. The only suitable action is `Get a verification code from the Google Authenticator app`; the classifier did not know this intermediate page and stopped for help before the stored TOTP could be used.

## What Changes

- Recognize the explicit Authenticator-app choice as a `totp_choice` screen.
- Click that exact choice, then continue through the existing TOTP input and retry rules.
- Share the behavior with Antigravity through the existing Gemini driver/flow.

## Capabilities

### Modified Capabilities

- `gemini-autologin`
- `antigravity-autologin`

## Impact

- `app/modules/autologin/local/gemini_screens.py`
- `tests/unit/test_autologin_gemini_screens.py`
- Focused OpenSpec delta and live Gemini/Antigravity acceptance.
