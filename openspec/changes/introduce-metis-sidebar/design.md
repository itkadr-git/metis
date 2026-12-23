## Decisions

Use the grouped floating sidebar and compact icon rail pattern of [AxonHub](https://github.com/looplj/axonhub/blob/v1.0.0-rc.6/frontend/src/components/layout/app-sidebar.tsx) with Metis's existing route table, React Router links, permission checks, language selector and session actions. Keep the existing Advanced disclosure and avoid a second set of routes.

Reserve the sidebar's space in the shell and its fixed status bar. The window remains the scroll owner. At narrow widths the rail yields to the mobile drawer; changing viewport size never overwrites the desktop preference. Blocked storage permits in-memory layout changes. No credentials or user identifiers belong in the preference.

## Verification

Exercise desktop, narrow layouts, identity and permission changes, quick navigation, stored layout choices, keyboard operation, locale selection, history, and overflow in a local browser. Compare the same synthetic dashboard data before and after the change.
