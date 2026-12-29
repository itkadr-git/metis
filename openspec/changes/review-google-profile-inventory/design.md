# Design

## Context

The earlier pool publishes a shared-bridge registry. Its labels can look like email addresses, but there is no verified Google subject or approved API project. The Metis dashboard provides a separate, filtered metadata response. Neither the ChatGPT migration tool nor a restore document represents these two inputs.

## Goals / Non-Goals

Give operators a reproducible worklist based on public profile numbers. Keep the current release boundary intact: no dedicated onboarding, session access, activation, model calls, writes or automatic linking.

## Decisions

- Use a lazily loaded CLI command with explicit inputs. Standard input lets the operator pipe one authorized snapshot without making another file. Reject malformed or mismatched lists instead of assuming a missing inventory is empty.
- Reuse strict JSON parsing and the provider response schema. Restrict the input surface to the shared registry and the Gemini-filtered account view. Reject unknown fields and bound reads before decoding.
- Count normalized email hints on both sides. Keep only a manually reviewable candidate for one-to-one matches. Keep stored lifecycle states distinct, including paused and retired. Neither an account key nor operator-supplied identity metadata proves control of an old profile.
- Emit only profile numbers and counts. Keep text for operators and stable JSON for local verification.

## Risks / Trade-offs

- A changed email or a stale snapshot can hide an existing account. The report calls these unmatched hints, and counts unusable target addresses separately.
- A brief review cannot establish the validity of existing sessions or authorize Gemini API charges. Project and catalog checks remain separate steps.
