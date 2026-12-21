## Why

A live auto-relogin reached an OpenAI authentication error saying that the account had been deleted or deactivated. The existing account-blocked phrases did not cover this wording, so the attempt waited in `need_help` instead of stopping permanently.

## What Changes

- Recognize `deleted or deactivated` as the existing `account_blocked` error.
- Preserve the existing permanent failure and halt behavior, with no automatic credential retries.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: terminal handling of a deleted/deactivated upstream account.

## Impact

- `app/modules/autologin/local/screens.py`
- `tests/unit/test_autologin_screens.py`
- Focused OpenSpec delta and live terminal acceptance.
