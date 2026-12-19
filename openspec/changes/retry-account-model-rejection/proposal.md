## Why

The existing stream retry path recognizes an account/model entitlement rejection only when its normalized code is `invalid_request_error`. Live OpenAI responses also use `model_not_found` for the same exact message, so those requests were surfaced instead of moving to another account.

## What Changes

- Recognize both normalized error codes for the existing exact account/model rejection matcher.
- Preserve exact-message matching and all ownership and replacement safeguards.
- Allow repeated account/model rejections to use the existing bounded account-attempt budget instead of stopping after the first replacement.
- Make the pinned account probe consume the upstream SSE stream and report terminal failures instead of treating the initial HTTP 200 as a successful model request.

## Impact

- `app/modules/proxy/helpers.py`
- Regression coverage uses the live `model_not_found` shape and proves retry on another account.
