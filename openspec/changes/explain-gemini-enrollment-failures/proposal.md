# Proposal

## Why

An administrator cannot tell a missing network route from a rejected grant or exhausted project quota. Some failures also lose their cause between provider verification and the dashboard.

## What Changes

- Preserve the known session and route failures throughout project discovery and the final check.
- Explain the next action in each dashboard language, including errors while loading projects. Keep unknown diagnostics private and retries explicit.

## Capabilities

### Modified Capabilities

- `account-providers`: actionable, localized recovery for Gemini API enrollment.

## Impact

Restricted Gemini pilot, dashboard add dialog, operator guidance and regression coverage. Existing clients retain the same response shapes.
