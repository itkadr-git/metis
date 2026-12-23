## Why

Two production auto-relogin attempts on fresh migrated profiles reached `need_help` on a blank/new tab. The launcher intentionally starts Chromium on `about:blank`, but the ChatGPT state machine had no initial navigation equivalent to the GitHub flow. A direct navigation to the intended OpenAI device URL immediately restored a recognizable authorization page.

## What Changes

- On the first ChatGPT decision, `about:blank`, `chrome://newtab/`, and the observed Chromium `https://start.duckduckgo.com/` start page SHALL navigate to the existing `CHATGPT_LOGIN_URL`.
- Known sign-in pages keep their existing first action; this is not a general retry or navigation-loop relaxation.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: define initial navigation for a fresh internal browser.

## Impact

- `app/modules/autologin/local/screens.py`
- `tests/unit/test_autologin_screens.py`
- Focused OpenSpec delta and live production-path acceptance on an isolated candidate.
