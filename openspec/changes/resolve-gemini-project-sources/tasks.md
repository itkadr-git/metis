# Tasks

## 1. Bind source configuration

- [x] 1.1 Reproduce the same mapping passing both projects on the previous adapter and review the release gate.
- [x] 1.2 Persist a project-bound Responses-only source from confirmed models. Test exact aliases, collisions, disabled entries and preservation of existing settings.
- [x] 1.3 Exercise the generic management and discovery routes to verify internal source isolation.

## 2. Resolve and revalidate access

- [x] 2.1 Read the live assigned key and the current grant inventory for discovery and selection. Test missing rights, project isolation and malformed mappings.
- [x] 2.2 Resolve the native model from the stored public name through JSON and SSE. Verify changes during model lookup and before the final frame stop issuance.
- [x] 2.3 Sync the capability and context, verify the canonical delta and run strict validation.

## 3. Integration

- [x] 3.1 Run the Gemini, source assignment, release-scope and adjacent route tests plus lint and type checks.
