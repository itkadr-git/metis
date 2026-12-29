# Design

## Context

Insertion defaults an omitted expiry to null. Replacement currently assigns only keys present in the document and explicitly clears only an omitted project. This leaves an expiry from an unrelated credential generation on the updated account.

## Goals / Non-Goals

Give creation and replacement the same semantics for optional credential metadata. Keep version 1 and the existing project and grant checks. Browser session registries are outside the backup format.

## Decisions

- Clear an absent expiry at the existing provider row update boundary alongside the missing project. Retain the allowlist and explicit values, including expired dates.
- Reuse the pre-apply snapshot for compensation and test the state before and after a verification error.
- Exercise export and restore with two isolated databases. Check local Gemini selection with a loopback catalog and independently controlled approval, including repeated import.

## Risks / Trade-offs

A missing expiry means unknown. A stored identity alone does not establish access to a Gemini project. The restore service remains offline and model discovery stays separate from data transfer.
