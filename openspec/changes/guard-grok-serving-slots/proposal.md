## Why

The source concurrency limit applies to a whole route. Per-account rotation alone can reuse a Grok account still answering a previous request. A second request must not be sent through an occupied identity or a different account that lacks access to the selected model.

## What Changes

- Use an explicit selection context for Grok dispatches, including model eligibility and exclusive use of one provider-account identity per worker.
- Return the existing temporary busy response when all otherwise eligible accounts are occupied. Preserve the empty-pool response when there are no eligible accounts.
- Tie account availability to the individual lease and its cleanup, through cancellation and failed opens.
- Recheck account and model eligibility after waiting for the egress route, immediately before sending credentials.

## Impact

`model-source-routing`, the provider serving pool and Grok lease settlement. The source-wide limit remains separate. No schema or deployment changes.
