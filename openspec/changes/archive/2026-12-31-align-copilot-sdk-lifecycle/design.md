# Design

## Context

The installed SDK exposes `rpc` only after a successful start. `list_models()` uses client authentication while model sessions require a per-session token provider. Client options default to allowing a logged-in CLI identity when no client token is supplied.

## Goals / Non-Goals

Restore the real constructor and quota boundary. Retain ownership checks and the current quota, grant refresh and no-replay policy. Live GitHub authorization and billing acceptance are separate.

## Decisions

Use one explicitly started and stopped SDK client per operation. Pass typed GitHub options with automatic login disabled and set the client token only for catalogs. Keep session callbacks owner-scoped. Empty mode requires a tool filter in addition to the registered definition, so creation and resume both allow only `custom:echo_marker`. Preserve application exceptions; handle SDK construction, startup, catalog and cancellation failures using safe service errors. On stop failure try force-stop, logging no SDK diagnostics; retain any confirmed work or primary error.

## Risks / Trade-offs

The native runtime refuses callback grants with at most 3600 seconds remaining. Surface this as a provider renewal conflict before runtime startup and check again at callback time. Catalog clients do not use that callback. The SDK owns local runtime cleanup. Tests exercise failed starts, stop failures, owner isolation and the installed SDK's typed catalog/quota path without contacting GitHub. Native smoke uses a provisioned SDK runtime and isolated data.
