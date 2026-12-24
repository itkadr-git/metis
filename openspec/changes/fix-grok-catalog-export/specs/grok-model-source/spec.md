# grok-model-source Delta

## ADDED Requirements

### Requirement: Catalog discovery uses the existing bounded client export

The Grok serving module SHALL expose the existing bounded `list_grok_models` client function and `GrokModelInfo` type used by onboarding and synchronization. The serving-module export SHALL refer to the same implementations as `app.core.clients.grok`; callers MUST NOT duplicate the catalog transport or parser.

#### Scenario: Stored account enters catalog synchronization

- **WHEN** onboarding calls the serving-module catalog function for a stored Grok account
- **THEN** it invokes the existing bounded client implementation without an attribute error
- **AND** the existing public synchronization route can provision the returned models under the normal ownership and access rules
