# Spec Delta

## ADDED Requirements

### Requirement: Gemini catalog views respect each operation's prerequisites

Internal Gemini discovery SHALL combine current access and scoped checks with dispatch pricing prerequisites for the applicable dollar limit. It MUST distinguish disabled, pending, running, verified and unpriced operations and explain unavailable actions in Russian. Client projections SHALL use only public fields of one selected project and MUST NOT call the provider, reserve usage, expose private metadata or enable public routes.

#### Scenario: Key policy changes after verification

- **WHEN** a key acquires a global dollar limit or one for the exact public model and a required price is absent
- **THEN** the next discovery reports the affected operation as unpriced even after a successful check
- **AND** an unrelated model limit does not suppress it, and text and image-output prices are evaluated separately

#### Scenario: Clients read a checked mapping

- **WHEN** internal discovery is projected into the existing Responses client formats
- **THEN** the list, individual item and streaming catalog agree on the public alias, protocol, effective budgets, tools and verified image input
- **AND** only streaming mappings are in the native catalog, and neither unpriced text nor an inaccessible mapping is offered for Responses
- **AND** generation and editing each require their own verification and never imply image reading, a hosted image tool or partial frames

#### Scenario: A check is pending or unavailable

- **WHEN** an image check is running, expires, fails or has no applicable permission
- **THEN** that function is not advertised, the operator can distinguish the reason from success and a new check is not suggested during an existing one
- **AND** checking another operation cannot unlock this one
