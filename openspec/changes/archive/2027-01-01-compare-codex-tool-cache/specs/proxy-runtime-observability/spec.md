## ADDED Requirements

### Requirement: Controlled Codex tool cache comparison

Settings SHALL offer an independent Codex comparison under the existing cache probe permission, pressure gate, replica lock and shared hourly budget. The plan MUST show the model, account, maximum calls and estimated input before explicit confirmation. The server MUST reject stale plans and unconfirmed runs before upstream traffic. The comparison MUST NOT change normal routing or the existing cross-account experiment.

#### Scenario: Confirmed paired comparison

- **GIVEN** a confirmed plan and an eligible pool
- **WHEN** the comparison runs
- **THEN** it uses one account, model and HTTP transport for at most eight sequential calls
- **AND** each of two fresh synthetic prefixes has one baseline and three comparisons relative to it: exact repeat, reordered tool fields and changed tool content
- **AND** no tool is executable and the second round reverses comparison order

#### Scenario: Preview and cancellation

- **WHEN** the operator opens Settings, cancels the dialog or submits a missing or non-boolean confirmation
- **THEN** the comparison consumes neither calls nor run budget

#### Scenario: Eligibility changes

- **WHEN** the planned account or model is replaced before confirmation
- **THEN** the server refuses the stale plan without sending
- **AND** a failure or loss of eligibility during a run stops further calls without switching accounts

### Requirement: Measured Codex cache series

For each variant the result MUST show measured and attempted comparisons and the ratio of summed cached tokens to summed input tokens over valid provider samples. Warmups and unmeasured calls MUST NOT contribute tokens. A missing ratio MUST be distinguishable from zero. Generated instructions, tool definitions, prefix, fingerprints and response content MUST be excluded from results, audit, logs and conversation archives.

#### Scenario: Unequal sizes and missing usage

- **WHEN** two repeats report 800 of 1000 and 0 of 4000 cached input tokens
- **THEN** the control shows 16% with coverage 2 of 2
- **AND** a variant missing one measurement shows coverage 1 of 2 and uses only the measured call
- **AND** negative, non-integer, absent or excessive cached counts are not measurements

#### Scenario: Operator reads a small sample

- **WHEN** the operator views the variant rows in Settings
- **THEN** the display distinguishes the control, field reorder and content change, flags insufficient sample size for conclusions, and renders absent cache data separately from a measured zero
