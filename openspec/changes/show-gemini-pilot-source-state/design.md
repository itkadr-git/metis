# Design

## Context

The private pilot stores the account catalog and the project source separately. The existing list joins Grok and Cursor settings only. A successful poll refreshes the account list before model preparation begins.

## Goals / Non-Goals

Let the operator inspect the actual saved mapping, including after an ambiguous response. Do not infer access for any client, create mappings as a side effect, or open Gemini in ordinary builds.

## Decisions

- Project the stored source, catalog and granted policy on each authorized read. Use the existing enrollment key format, model observation queries and mapping validator. Restrict results to exact approved `gemini/<slug>` pairs. A source may be shared within a project, so label the result as project setup, not an account's last action.
- Return an optional `geminiSetup` object instead of adding private source details to the generic management schema. Redact the Google subject on server-issued Gemini records. Recheck the actor, grant identity and permitted scope after storage reads.
- Invalidate provider list queries after every confirmed submission settles. Gate the row on the server offer and the active administrator and discard malformed summaries. Keep the existing separate consent and failure handling.

## Risks / Trade-offs

- An account may have several catalog entries but only one prepared mapping. Intersect mapping, inventory and permit, retaining only currently valid entries.
- A stale grant or incompatible source can resemble an unconfigured account. Return a specific non-ready state with no models and do not silently repair it.
