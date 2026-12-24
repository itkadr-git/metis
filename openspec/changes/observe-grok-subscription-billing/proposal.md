# Observe Grok subscription billing

G04A requires tariff and quota observations alongside per-account model capabilities. Metis currently recognizes exhausted quota only from an inference error and has no durable tariff or billing snapshot.

Adapt the confirmed Sub2API billing mechanism: read `GET /v1/billing?format=credits` and `GET /v1/billing` through the existing bounded egress policy during successful catalog synchronization. Store a normalized snapshot per provider account, expose it through the existing `sourceSetup` view, preserve successful domains after partial failures, and reject writes from superseded grants or attempts. Billing failures must not undo a successful model-catalog refresh or trigger another OAuth exchange.
