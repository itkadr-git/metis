# Design

## Context

The pilot already maps an enrolled owner to one approved project. The saved row and the temporary client catalog depend on the same grant and inventory. The internal synchronizer supports complete replacement, an exclusive lease, page checks and guarded publication, but had no operator route.

## Goals / Non-Goals

Enable one explicit metadata check on a current enrollment. Preserve source configuration, client grants, lifecycle controls and billing boundaries. The normal server has no such operation.

## Decisions

- Return an opaque refresh reference only to the authorized operator on eligible rows. Bind it to the worker, session, exact stored grant, expiry, project policy and latest observation. A bare account key or refresh timestamp cannot detect replacement with an identical timestamp.
- Reuse the pilot route and project checks, one worker-local serving pool and the existing catalog synchronizer. Reject concurrent ownership. Verify the administrator, project permit and route throughout discovery and inside the publication transaction. No database lock spans Google HTTP calls.
- Return only a fixed status and the count of permitted models. Use the existing localized failure vocabulary and log a bounded outcome. The account list remains the source of configured names; catalog observations do not create mappings or assign keys.
- Disable repeated submissions while pending and re-read the account list after every outcome. Show uncertain delivery without replaying the POST. Keep results local to the same operator and row.

## Risks / Trade-offs

- A worker restart or a different browser session invalidates references. Reopen the current list for a fresh reference.
- A valid inventory can contain no permitted models. Show this explicitly; temporary failures retain the previous complete observation.
