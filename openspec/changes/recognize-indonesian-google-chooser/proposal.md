## Why

After the first-party OAuth warning, the live Google flow reached an Indonesian account chooser (`Pilih akun`, `Gunakan akun lain`). The chooser logic already protects the record's own email tile, but its localized labels were absent, so the page became `page_stuck`.

## What Changes

- Recognize the observed Indonesian account-chooser labels.
- Preserve the existing own-email / explicit-other-account selection rules and busy-page handling.

## Capabilities

### Modified Capabilities

- `gemini-autologin`
- `antigravity-autologin` through the shared Google flow.

## Impact

- `app/modules/autologin/local/gemini_screens.py`
- `tests/unit/test_autologin_gemini_screens.py`
- Focused OpenSpec delta and live continuation.
