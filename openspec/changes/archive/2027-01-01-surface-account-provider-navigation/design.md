# Design

## Context

The dashboard has separate Codex and provider inventories, different permissions, distinct credential flows and a strict boundary between saved identities and model availability. In the 6da5803 deployment at 1440 × 940, the provider filter started below the first viewport. Its generic empty message told a Gemini operator to connect Grok.

## Goals / Non-Goals

Bring navigation, counts and search above both lists. Preserve storage, routing, access policy, credential handling, legacy links and existing account-specific actions. This change does not enroll accounts or activate providers.

## Decisions

Follow the type selector pattern of AxonHub v1.0.0-rc.6, using Metis permissions and exact provider keys. Derive counts from the existing complete list for each store. Filter locally on a common snapshot, without issuing one request per tab. Keep the selected provider in the URL and search text in memory. Keep the Codex list, selection and routing diagnostics scoped to Codex. Provider-only views skip unrelated credit checks. Unavailable onboarding is a property of the current UI session, independent of stored rows. Reset scoped action state when switching provider.

## Risks / Trade-offs

Permission changes and failed refetches can leave cached rows behind. Suppress stale provider data on error or access loss, retain other authorized records and offer manual refresh. A stored count cannot establish eligibility. Browser history and the current page can preserve existing selection links without persisting user-entered search terms.
