## Decisions

Reuse the stored source setup, API key validation by ID and Responses source selector. Reject a mismatch with an enforced model instead of substituting it. Bind the probe to the stored grant generation with the serving pool's required-owner selection, without registering conversation state.

Use the existing Grok stream opener and completion collector with a fixed, non-stored request. The operator action uses the key as an access-policy check; it does not enter the public Responses accounting path. Existing Grok serving-health settlement still applies. Billing is the last stored observation, not a new billing query or evidence of a per-probe charge.
