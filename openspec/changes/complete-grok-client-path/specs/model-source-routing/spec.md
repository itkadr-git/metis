## MODIFIED Requirements

### Requirement: Grok subscription sources serve streaming Responses only

The Responses selection paths SHALL match `grok/<slug>` only to an enabled `grok_subscription` source declaring the exact public ID and streaming support, inside the API key's source scope and exact allowlist. Managed sources MUST require explicit assignment. Other request shapes SHALL retain their capability gates. Discovery SHALL use the separate Grok projection defined by model-catalog-compat.

#### Scenario: An enabled assigned Grok source serves a streaming request

- **GIVEN** an enabled `grok_subscription` source declaring streaming
  Responses support for `grok/grok-code-fast-1`, and an API key assigned to
  that source
- **WHEN** the client posts `stream: true` `/v1/responses` for that model
- **THEN** the request is dispatched to the Grok source, the public model id
  governs policy, settlement and the request log, and the upstream model id
  appears in the relayed payload only

#### Scenario: A disabled Grok source is refused without a subscription fallback

- **GIVEN** a `grok_subscription` source, or one of its models, that an
  operator disabled
- **WHEN** a client requests its `grok/<slug>` model
- **THEN** the proxy answers `503 model_source_disabled` naming the Grok
  subscription model source and never dispatches the request to a
  subscription account

#### Scenario: Non-Responses shapes stay gated to OpenAI-compatible sources

- **GIVEN** an enabled `grok_subscription` source
- **WHEN** a chat completions, audio transcription, embeddings, decisions, or
  system one request names one of its `grok/<slug>` models
- **THEN** no Grok source is selected for that request

#### Scenario: A different source cannot claim a Grok name

- **GIVEN** another source also declares the same `grok/<slug>` ID
- **WHEN** a key assigned only to that other source requests streaming Responses
- **THEN** it cannot discover or dispatch the Grok model through that source
