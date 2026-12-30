# Design

## Context

The official SDK offers `mode: empty`, per-session token providers, `create_session`, `resume_session`, `send_and_wait`, `abort` and `delete_session`. The application must own authorization before every one of those operations; runtime session IDs alone are not authority.

## Goals / Non-Goals

Implement a second-turn, owner-isolated SDK session with an explicit custom tool and clean cancellation. Do not enable ambient CLI tools, shared runtime tokens, BYOK, generic model pooling or paid overages.

## Decisions

- Store `copilot_sessions.id` with provider/account and dashboard-owner foreign keys, model, lifecycle and usage timestamps. A cancelled session cannot be resumed.
- Use one runtime connection per operation with `mode: empty`, a per-owner base directory and a fifteen-minute idle timeout. The same session ID is resumed across operations; no session is shared across owners.
- Each operation reloads the account and checks lifecycle, owner and access-token expiry. Token plaintext exists only in the decryptor and per-session token provider response.
- Use `github.token_provider` for creation and resume. The provider returns the current token and remaining lifetime, never a shared service token.
- Register only the custom `echo_marker` tool and an approval handler for that tool. No ambient tool, filesystem or skill is enabled.
- Cancellation calls `abort` then `delete_session` and marks the row cancelled. Cross-user or expired access returns safe not-found/auth errors before any SDK call.

## Risks / Trade-offs

Per-operation runtime creation is slower than a managed runtime pool, but gives a small isolation boundary for the pilot and can later move to external runtimes without changing ownership. Local tests use a fake SDK boundary; live acceptance must separately verify a real runtime, subscription, model and quota.
