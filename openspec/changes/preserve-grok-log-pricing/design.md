## Context

Key reservations need an explicit source cost override, including zero, to avoid falling back to subscription pricing. This is not sufficient evidence for a request-level catalog valuation. Grok has an observed cache flag and the existing log cost is nullable.

## Decisions

- Use the selected public model's rates at dispatch time. Require rates for every non-empty component. A missing cached rate inherits input. If cache usage is unknown, the input amount is only determined when the effective input rates agree. A missing usage record or an entirely unpriced model yields null.
- Keep the settlement calculation and its fallback separate. Do not write estimates as observations. Return only the stored Grok total, preserving positive amounts below the normal rounding threshold. Do not compute components using OpenAI metadata.
- Old Grok zeroes without usage provenance are ambiguous. Treat them as unknown at read time, without rewriting the database. A recorded positive amount survives catalog changes. Existing totals across mixed traffic are outside this per-request contract.
- The list and details show unavailable, explicit zero and sub-cent costs distinctly. A calculated amount describes the configured catalog, not the subscription invoice.
