# Proposal

## Why

The Gemini transport currently receives a pre-built model mapping and an access resolver from its caller. The same mapping can pass validation for different projects. Discovery and execution need one project-specific source selection backed by stored assignments and current account evidence.

## What Changes

- Configure an internal Responses-only Gemini API source per approved project, with exact public IDs and explicit native model mappings from a current grant.
- Resolve models and request scope from the selected project, current owner, active assigned key and enabled mapping. Re-read access during transport.
- Keep internal sources outside the released dashboard and client routes. Preserve operator configuration and avoid publishing routing metadata.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require project-bound internal Gemini mappings, discovery and execution with access revalidation.

## Impact

Internal adapter, source repository and guards, existing source tables, isolated tests, OpenSpec. Public release scope and billing approval stay separate.
