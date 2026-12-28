# Spec Delta

## ADDED Requirements

### Requirement: Gemini function steps preserve native parts and result ownership

The signed Gemini function adapter SHALL project only complete successful steps with a signature on the first function call. It MUST preserve the exact model parts, including ordering, opaque signatures and optional native call IDs. Client-facing items SHALL use distinct public call IDs and MUST NOT expose signatures or native IDs. Only a successful commit under the original scope may publish replay evidence. Evidence MUST be bounded by time, item count and bytes.

#### Scenario: Parallel results arrive in reverse order

- **WHEN** a caller echoes the issued calls and returns one text result per call in reverse order
- **THEN** the adapter restores the original model step followed by one user step with all function responses in call order, exact names and original IDs only where present

#### Scenario: Sequential steps

- **WHEN** a caller continues a second signed function step after the first result
- **THEN** both earlier steps keep their own signatures and results at their original positions

#### Scenario: Untrusted or incomplete replay

- **WHEN** a binding is missing, expired, evicted, from different access, account, grant, project, source, model or conversation, or the preceding contents or issued step have been modified
- **THEN** the adapter refuses the history locally before forwarding and discloses no provider state
- **AND** duplicate, orphan, incomplete, interleaved or unrepresentable calls and results are refused before forwarding
