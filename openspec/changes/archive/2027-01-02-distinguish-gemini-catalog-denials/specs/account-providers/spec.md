## ADDED Requirements

### Requirement: Gemini catalog refusals identify the recovery action

The authorized pilot account list SHALL distinguish a current rejected Google authorization from a denied Gemini project. Both refusals MUST withhold model names and private catalog visibility. The dashboard SHALL localize the action and classify each affected row once, without starting an operation during a read.

#### Scenario: Authorization rejected during a catalog refresh

- **WHEN** the current Gemini catalog attempt receives a Google rejection of the active credential
- **THEN** its publication also marks that same grant as requiring sign-in, and the dashboard identifies the rejected authorization under reauthentication
- **AND** only an eligible account with a current renewal permit can offer explicit sign-in for the same owner

#### Scenario: Google denies the project

- **WHEN** the catalog reports a project access denial, including an embedded denial
- **THEN** the account retains its lifecycle and the dashboard directs the operator to check project permissions and API enablement under model setup
- **AND** a later complete authorized refresh replaces the refusal, while a temporary provider failure alone preserves an existing valid inventory

#### Scenario: A late refusal is no longer current

- **WHEN** a newer attempt wins, the owner grant changes or an operator pauses the account before the refusal is published
- **THEN** the old refusal cannot change the new observation or require sign-in for that account
