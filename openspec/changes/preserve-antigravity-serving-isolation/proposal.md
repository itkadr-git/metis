## Why

Stored Antigravity OAuth sign-in credentials and activation metadata do not authorize a third-party raw model proxy. Pin that boundary in the model-source integration.

## What Changes

Add regression coverage that an ACTIVE Antigravity account cannot substitute for a Grok serving account, and validate the existing generic credential-rotation guard against Antigravity rows using synthetic grants.

## Capabilities

### Modified Capabilities

- `account-providers`: explicitly exclude Antigravity sign-in credentials and activation metadata from model-source serving.
