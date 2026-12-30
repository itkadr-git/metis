# Design

## Context

GitHub supports user OAuth tokens for the Copilot SDK. Device flow lets the application prove identity without collecting a token in the browser. The official multi-user SDK contract then uses that token per session with `mode: empty`; this slice establishes only the durable identity and owner needed by that later adapter.

## Goals / Non-Goals

Implement secure start, one-poll-per-request, status and explicit cancellation. Bind each flow to a dashboard user and each stored account to a verified GitHub user and required organization. Do not serve models, create SDK sessions, add a shared runtime, choose billing or enable paid overages.

## Decisions

- Require `dashboard_settings.copilot_oauth_client_id` and `dashboard_settings.copilot_required_organization` only when start is called. Their absence disables onboarding without adding environment fields or affecting other providers.
- Keep device codes in bounded process memory, expire and prune flows, serialize each flow's poll and keep unrelated flows independent. Terminal flows drop device codes and repeated outcomes perform no provider I/O or duplicate audit.
- Require `DashboardPrincipal.user_id`. Other dashboard users receive the same not-found result as an unknown flow and cannot poll or cancel it.
- Exchange the device grant once, then verify `/user` and `/user/orgs`. Persist only after identity and organization match. Derive `copilot-user-<32 hex>` from the verified numeric GitHub ID, store that ID as `identity_subject`, organization as `provider_project_id` and dashboard user as `owner_user_id`.
- Reject a GitHub subject already owned by another dashboard user without changing credentials or ownership. Reauthentication by the same owner preserves the existing lifecycle and account key.
- Audit success once without GitHub subject, organization, device code or token. Return safe account facts only.

## Risks / Trade-offs

The connector needs an explicitly configured GitHub OAuth App and organization. Missing configuration refuses start, so routes can exist while this deployment remains disabled. Live organization policy, subscription and SDK quota are acceptance prerequisites, not facts inferred from onboarding.
