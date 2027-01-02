# Design

## Context

The inventory stores profile metadata. A separate owner supplies a prepared client, current capability checks and a media reader. Gemini Web returns a mixed list of search and generated images, mutable reply metadata and possible intermediate images. Its file saver can write a truncated image and accepts a directory as its path.

## Goals / Non-Goals

- Deliver one confirmed generated raster, or a single safe failure, for generation and single-file edits.
- Keep web session preparation, external media transport, enrollment, billing policy and public routing separate.

## Decisions

- Start an independent chat with the exact selected model, explicit image tool and at most one validated in-memory original. Do not select an earlier image from chat history. Check permission for the operation independently of the client's general image tool list.
- Drain the bounded reply stream and close it using the same single-read ownership pattern as text. Ignore intermediate previews and use the final candidate's generated collection only. Compare the frozen image identity to the final chat, client and reply before handing the result to the scoped reader.
- Read bounded bytes into memory, verify the container and actual format off the event loop, and reject a byte-identical edit. Reuse GeminiImageResult and the existing Images JSON/SSE translation. Never pass driver exceptions or provider URLs to the translator.
- Require successful settlement of the unmetered operation and a current access check before delivery. The Images stream contains one final result and a terminator. An attempt can fail before the stream is opened.

## Risks / Trade-offs

- A byte comparison detects an unchanged file, but cannot prove the requested semantic change. The existing pixel probe is useful for independent acceptance.
- Web response usage is unknown. A caller requiring measured usage cannot authorize unmetered delivery. Only the owner of the prepared session can configure the media reader and authorize a turn.
