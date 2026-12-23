## ADDED Requirements

### Requirement: Review source scope changes before saving an API key

When editing a key the dashboard SHALL preview added and removed sources, distinguish restricted and unrestricted access, and require explicit confirmation before clearing the restriction. Source edits SHALL submit the complete chosen list with the original `expectedSourcePolicy`. Unchanged assignments MUST be omitted. A stale comparison SHALL trigger a fresh review without automatic submission.

#### Scenario: Add Grok to an existing selection

- **WHEN** the operator adds Grok to a scoped key and saves
- **THEN** the preview names Grok and the request retains existing selections without changing unrelated policies

#### Scenario: Remove the last selection

- **WHEN** the final source is deselected
- **THEN** the dashboard explains the scope change and requires confirmation before submitting an empty list

#### Scenario: Review a conflict

- **WHEN** the server rejects an outdated source comparison
- **THEN** the editor shows the changed policy and requires a new operator decision, without a duplicate notification blocking the review action

#### Scenario: Review source changes on a compact screen

- **WHEN** an operator edits a key or reviews a conflict on a 320×568 or 390×844 screen
- **THEN** the entire dialog, title, Close and Save controls stay inside the viewport
- **AND** the operator can scroll to the comparison, confirmation and last form control inside the dialog
