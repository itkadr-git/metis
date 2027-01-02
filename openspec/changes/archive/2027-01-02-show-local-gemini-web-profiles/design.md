## Context

The account selector counts provider records. Imported web profiles are local records, independent of Gemini API enrollment. The administrator endpoint reports an original number, email, import time and `unverified` per profile.

## Goals / Non-Goals

- Make transferred profiles easy to locate and review without mixing them into API availability or issue counts.
- Keep this screen read-only. Sign-in, imports and serving decisions happen separately.

## Decisions

- Show a distinct Web inventory on the normal Gemini tab, ahead of the API list. Label API counts and place the web total with the web rows. Reuse the Accounts search field, with exact numeric lookup and case-insensitive email matching. Limit long lists with local page controls.
- Show the original number, address, local import time and an explicit unverified sign-in state. Localize the count, error and empty states. Use compact rows that wrap on small screens.
- Mount a separate read only for a named preset administrator with both full read grants. Bind the query and search to the operator. Cancel outstanding reads on unmount, discard the previous private query on access change and never display stale results on an error. Reuse the existing API client and validation utilities.

## Risks / Trade-offs

- A saved Gemini API account may have the same address as a web profile. Distinct sections and counts preserve both identities.
- Imported profiles do not establish session health. The web status is shown exactly as observed and contributes no issue counts.
- Failed reads must not look like zero profiles. Display a retry action and keep the API section independent.
