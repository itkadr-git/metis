## ADDED Requirements

### Requirement: Pool health counters distinguish reauthentication from stopped attempts

The autologin queue overview SHALL separately display the number of pool accounts in `reauth_required`, the number of accounts whose automatic attempt is halted at `email_code`, and the total number of accounts whose automatic attempt is halted. These counters SHALL be derived from the corresponding pool-account and automatic-attempt fields and SHALL remain separate from the mutually exclusive running, queued, needs-action, errors and completed categories.

#### Scenario: Reauthentication and halted attempts are counted independently

- **WHEN** one pool account requires reauthentication and is halted at `email_code`, while another active pool account is halted after a browser failure
- **THEN** the overview reports one reauthentication, one halted email-code attempt and two halted attempts in total
- **AND** these values do not change the queue-category counts

#### Scenario: A working account is not reported as requiring reauthentication

- **WHEN** an active pool account has no halted automatic attempt and is not in `reauth_required`
- **THEN** it does not increment any pool-health counter
