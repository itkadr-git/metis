# Proposal

## Why

Gemini image requests are always treated as unpriced, so a client with a dollar limit cannot use even a reviewed image rate. Text, thinking and image output can be priced differently within one response.

## What Changes

- Allow a trusted project mapping to declare a separate USD rate card for image operations. Keep existing mappings unpriced until explicitly configured.
- Base the admission estimate on the configured rates and the existing bounded request budget. Use a single final provider snapshot for both the debit and request log.
- Withhold output on dollar-limited attempts that cannot be valued safely. Preserve the existing unpriced token path and the separate text path.

## Capabilities

### Modified Capabilities

- `model-source-routing`: price internal Gemini generation and single-image editing with explicit rates and final measured usage.

## Impact

Internal Gemini mapping, accounting, key reservation estimates and tests. No schema or public connector changes. Rates are operator inputs; no scheduled or live provider calls.
