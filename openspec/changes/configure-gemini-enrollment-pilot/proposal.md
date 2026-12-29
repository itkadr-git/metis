# Proposal

## Why

The API enrollment pilot accepts callbacks for deployment policy only in Python. An operator needs to validate and supply one approved deployment configuration before the first owner can sign in.

## What Changes

- Provide an offline check and an explicit, isolated assembly of the existing pilot from a private file.
- Scope it to the designated administrator, Google subject, project, billing mode, native model list and authorized egress. Reject unsafe inputs and withdrawn approvals without revealing their values.
- Keep the ordinary server and release scope independent of the pilot configuration.

## Capabilities

### Modified Capabilities

- `account-providers`: private, revocable configuration and preflight for one Gemini API enrollment pilot.

## Impact

Operator CLI, pilot assembly and operator guide. Uses existing Google owner proof, project and catalog checks. Separate from client access and live acceptance.
