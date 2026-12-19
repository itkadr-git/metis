## Why

The dashboard supports English, Simplified Chinese, and Korean, but Alex requires Russian to operate the pool comfortably.

## What Changes

- Add a complete Russian translation resource with the same keys and interpolation placeholders as the English resource.
- Add Russian to supported-language detection and both language selectors.
- Preserve English fallback for unsupported locales and missing translations.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `frontend-architecture`: The dashboard can be displayed in Russian on desktop and mobile language selectors.

## Impact

Frontend locale resource, language detection, selector labels, focused tests, and the deployed dashboard image. No proxy, database, account, routing, or API contract change.
