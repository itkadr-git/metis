## Why

A live Gemini sign-in reached Google's first-party OAuth warning in Indonesian. The page asks the operator to confirm that Gemini Code Assist / CLI came from Google and offers `Login` / `Batal`. Its trust wording and `Login` consent button were absent from the classifier, while the page's loading flag led to `page_stuck`.

## What Changes

- Recognize the exact English/Indonesian first-party download trust wording as consent.
- Allow the `Login` button only in that recognized consent context.
- Preserve owner help for unrelated warning pages.

## Capabilities

### Modified Capabilities

- `gemini-autologin`
- `antigravity-autologin` through the shared Google flow.

## Impact

- `app/modules/autologin/local/gemini_screens.py`
- `tests/unit/test_autologin_gemini_screens.py`
- Focused OpenSpec delta and live continuation of the current attempt.
