## Why

A client can rotate its API key while retaining the same database ID and source assignments. Gemini's private catalog distinguishes key generations, but the internal project adapter derives turn ownership from the ID and policy alone. This leaves an in-flight turn and its local evidence ambiguous across a rotation.

## What Changes

- Bind internal Gemini turns to the credential generation selected at dispatch and recheck it before sending contents and publishing a result.
- Separate signed tool continuations, local conversation observations and image verification by generation, even for an identical session and policy.
- Preserve configured access for a new request and existing settlement rules.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: define the effect of replacing a client credential during and between Gemini turns.

## Impact

Internal Gemini source selection, transport checks, scope identity, integration coverage and operator guidance. Uses the existing API key review service. No schema, dependencies, public routes or deployment changes.
