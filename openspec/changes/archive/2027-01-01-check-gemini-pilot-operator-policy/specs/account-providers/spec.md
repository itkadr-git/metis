## ADDED Requirements

### Requirement: Gemini pilot verifies local operator eligibility before launch

The private Gemini launcher SHALL apply the same local gates to `preflight` and `serve`. It MUST require a current permit, isolated deployment, readable store and its designated active preset administrator with a local password, no pending password change and admission under the stored local sign-in policy. It MUST reject missing or unknown policy. Refusals MUST identify the failed stage in Russian without private values or raw diagnostics.

#### Scenario: An administrator checks the private installation

- **WHEN** the administrator runs `preflight` with the approved installation
- **THEN** it reads only local prerequisites and reports `local_checks_passed`, the declared billing mode and model count
- **AND** it opens no listener, initiates no authentication or remote request, and makes no database or access changes

#### Scenario: Only emergency sign-in is allowed

- **WHEN** the local policy permits only emergency accounts and the named operator lacks the designation or a configured second factor
- **THEN** both commands refuse before starting a server, even if a different qualifying emergency administrator exists
- **AND** a qualifying designated operator can pass the local policy gate

#### Scenario: Settings or operator change after preflight

- **WHEN** the deployment, operator, policy or permit no longer qualifies before `serve`
- **THEN** launch independently checks the current state and refuses
- **AND** the permit-only `check` command remains independent of the installation and its database
