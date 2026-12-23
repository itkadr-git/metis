## Why

Operators need a common workspace across dashboards, accounts and model access. The current horizontal navigation crowds longer translated labels and offers no compact desktop view. The Russian interface should use the same structure as the other locales.

## What Changes

- Use a collapsible left navigation panel on wide screens and a scrollable navigation drawer on narrower screens. Keep the existing horizontal layout selectable.
- Share link definitions, route permissions, active state, account reset indicators and access to advanced tools across layouts. Preserve window scrolling, route history and hash targets.
- Show Metis branding and localize the navigation controls in all supported languages.

## Capabilities

### Modified Capabilities
- `frontend-architecture`: navigation placement, controls, branding, reset indicators and locale behavior.

## Impact

Authenticated dashboard layout, navigation and browser-local preferences. No API changes.
