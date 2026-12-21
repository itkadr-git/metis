## Why

Cursor onboarding establishes an account credential, while the official API overview offers agent workflows rather than a standalone model-inference contract.

## What Changes

Cover both stored Cursor credential profiles in the existing model-source isolation regression.

## Capabilities

### Modified Capabilities

- `account-providers`: keep Cursor onboarding credentials out of model-source serving.
