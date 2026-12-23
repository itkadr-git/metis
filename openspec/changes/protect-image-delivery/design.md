# Design

## Context

Images are delivered inline in the POST response. The Responses adapter constructs public events and JSON entries, while the native adapter preserves provider metadata. The request ID is a diagnostic identifier. The optional operator archive is governed by its own dashboard permission.

## Goals / Non-Goals

Keep output scoped to the requesting client. Verify the existing key lifecycle, and keep ordinary prompt-cache affinity independent from HTTP response storage. Leave shared file hosting, gallery and job management outside this change.

## Decisions

Build delivery headers once after model and input checks. Send `private, no-store` and `Vary: Authorization` for inline results and prevent transformations of the streaming body. Strip provider link fields on the native JSON envelope and its image entry during existing off-loop validation. Retain the native image ID, request ID, usage, actual format and inline bytes. Exercise the opt-in archive using a separate operator session and temporary files. Its authenticated read endpoint returns full records, potentially including images, so its successful responses also need `private, no-store`.

## Risks / Trade-offs

An inline response remains available to a client that saves it. A new generation POST is a new operation. Neither a provider identifier nor a diagnostic request ID grants a Metis download capability.
