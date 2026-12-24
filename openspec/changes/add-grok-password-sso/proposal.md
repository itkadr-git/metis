# Add Grok password SSO onboarding

G03A requires a direct `email/password → SSO → Build OAuth` path with the existing browser flow as fallback. The current Metis Grok autologin supports only the browser path.

Add an optional YesCaptcha-bounded direct client that converts the SSO cookie through the official xAI device flow and persists resulting OAuth credentials through the existing encrypted onboarding. Preserve single-attempt ownership, cancellation, idempotent onboarding and secret-free outcomes.
