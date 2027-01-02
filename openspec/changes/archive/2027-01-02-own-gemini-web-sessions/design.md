# Design

## Context

Text and image adapters already validate an individual turn, but concurrent adapters can open two chats on the same transport. The local inventory contains normalized identities, not access grants. Provider account selection is for enrolled accounts and cannot interpret this inventory as enrollment.

## Goals / Non-Goals

**Goals:** One worker-local registry coordinates prepared clients, confirmed text history and operation-specific authorization across both exchanges. Limit retained state and expose explicit retirement, expiry sweep and shutdown.

**Non-Goals:** Obtaining login material, handling provider challenges, storing sessions, initiating live traffic, advertising models, changing inventory status or coordinating multiple replicas.

## Decisions

- Accept an exclusive handoff of an already authorized client. A failed attachment leaves it with the caller. Match the trusted grant to the imported organization, number and normalized address at attachment and before each turn. Revalidate the caller's grant and client transport inside the existing delivery guards, avoiding a database lookup per streamed token.
- Reject concurrent work rather than queue it behind a potentially slow image operation. Claim synchronously before awaiting admission; keep the claim through stream cleanup and terminal delivery. Cap per-profile text histories and never evict a confirmed position for a failed new request.
- Retire by number and generation. Mark affected entries unavailable before waiting. A shared close task waits for the current turn to release the profile, then bounds client close separately. A failed close keeps its slot unavailable. Keep cancellation of one waiter separate from the shared close. The registry owner calls the expiry sweep and shutdown explicitly; no unowned timer loop is needed.

## Risks / Trade-offs

- Local exclusion only applies to one registry. The serving worker must use a single instance and a trusted authority that verifies the active identity and enforces caller permissions. The registry issues a fresh generation identifier upon successful attachment.
- A stale grant or missing inventory entry can interrupt a request. Preserving the last confirmed conversation and refusing silent replay protects the requesting client. A deployment must still provide a validated driver and session authority.
