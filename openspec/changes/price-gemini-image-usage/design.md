# Design

## Context

The project adapter already owns selection, key reservations, a single settlement latch and verified file delivery. Its image path records tokens but disables catalog rates. A text rate alone cannot cover images. See https://ai.google.dev/gemini-api/docs/pricing and https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta (`UsageMetadata` and `ModalityTokenCount`).

## Goals / Non-Goals

Price synchronous generation and single-image editing with explicit project-specific rates. Preserve token-only behavior, neutral failures and existing client scope. No automatic pricing feed, live spend, additional provider calls, subscription entitlement changes or new public routes.

## Decisions

- Store one optional, bounded `image_rates` object in strict mapping metadata, never in the public model. Its USD rates per million are shared text/image input, optional cached input (otherwise same), text/thinking output and image output. Require explicit configuration. New setup preserves existing aliases and operator prices. Bind image evidence to these values, including an in-flight rate change with identical database timestamps.
- Reuse the normalized reservation input/output budgets. For cost admission use the higher rate on each side, rounded up to whole microdollars and subject to existing remaining-headroom policy. Only internal code can supply this estimate. A missing rate card refuses a dollar-limited operation before provider I/O.
- Only final usage at STOP or in its trailer supplies image valuation. Validate the output split (TEXT/IMAGE), keep thinking separate, and price the cache only when known or irrelevant. Never infer categories from file size. Use exact decimal microdollars for the log and truncate the sum once for key settlement. Preserve the same amount on local decode failure. Unpriceable final usage yields a safe refusal and releases a dollar reservation; without a dollar limit retain measured tokens with null cost. Keep native details private.

## Risks / Trade-offs

Catalog estimates depend on operator-entered rates and provider metadata. No pricing from incomplete modality evidence or per-file charges. Revert by removing optional image rates before downgrading an initialized mapping and reverting this change.
