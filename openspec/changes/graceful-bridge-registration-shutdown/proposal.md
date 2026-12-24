# Graceful bridge registration shutdown

The prompt-SIGTERM integration test intermittently catches `bridge-ring-registration` being cancelled inside SQLAlchemy commit and aiosqlite connection close. Stop registration cooperatively through the existing lifespan stop latch, concurrently stop periodic owners, and retain cancellation only as the deadline fallback.

Also include the already-added Grok request-attribution revision in the subscription release-upgrade rehearsal so the complete release chain is exercised.
