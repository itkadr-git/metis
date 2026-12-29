# Design

## Context

The serving pool uses the last successful observation and the credential timestamp. A new Gemini account has no observations. Replacing a grant in the same project with the same timestamp currently leaves the old model list eligible.

## Goals / Non-Goals

Bootstrap an internal inventory from the official Gemini API and retire stale grant evidence. Keep model visibility in the public build, onboarding, inference authorization, billing decisions, background jobs and source configuration separate.

## Decisions

- Use the existing pool with an exclusive, exact-owner selection and no initial model constraint. Require explicit API project authorization before selection and check the same authority and lease before each page and publication. Use the same fixed Google host, route validation, bearer and project headers, bounded JSON reader and error vocabulary as the generation adapter.
- Fetch only model metadata. Follow bounded opaque page tokens with a fixed page size, reject invalid rows and pagination cycles, and keep only canonical model IDs offering `generateContent`. A complete empty result and an explicit provider denial retire prior access. Transient or malformed responses and cancellation retain the last successful inventory on an unchanged grant.
- Use the account and sync rows as the serialization point. A short transaction starts an attempt; another checks its identity and active unexpired grant and publishes the complete inventory. Do not hold a database lock across HTTP. A superseded attempt cannot overwrite a newer one. No schema change.
- A Gemini grant replacement invalidates the observation in the same transaction, including import, rotation and restore with identical timestamps. Rollback restores the matching previous local evidence or retires a conflicting attempt. No additional backup is created.

## Risks / Trade-offs

A model list describes available methods, not inference entitlement. Model checks and actual generation remain separate. Page and row limits bound memory and work; an incomplete inventory fails as a unit. Authorization loss stops the operation without logging provider data.
