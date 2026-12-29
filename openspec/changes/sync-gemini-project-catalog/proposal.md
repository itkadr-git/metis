# Proposal

## Why

Gemini generation requires a current account model observation, but the only writer on this path is a test fixture. A complete discovery pass must precede serving and must stay bound to the exact grant and project across refreshes and restores.

## What Changes

- Synchronize the Gemini API model list through an explicitly approved project, with bounded pagination and a verified account owner.
- Publish only a complete generation inventory, guard concurrent attempts and distinguish an empty catalog or denied access from temporary failures.
- Invalidate stale evidence on a replaced Gemini grant, including a same-project restore, and test the transition from an empty store to inference on loopback.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: define Gemini project discovery, atomic publication and grant replacement.
- `account-backup-restore`: protect Gemini inventory across changes to the restored grant and compensation.

## Impact

Internal Gemini adapter and account catalog storage, restore consistency, tests and spec context. Existing tables suffice. Public connector registration, approval policy, live accounts and client routing stay outside this change.
