# Design

- A direct worker runs before the existing browser worker when a YesCaptcha key is available. Missing key, solver failures and unsupported password-login responses fall back to the browser. Explicit credential rejection is terminal and is not retried through another channel.
- The direct client uses an attempt-local aiohttp session and cookie jar. Password and raw SSO values never enter durable state, attempt heartbeats or logs.
- SSO conversion reuses the official `auth.x.ai` device-code and token clients. The expanded Build scope includes conversations read/write. Consent approval follows only allowlisted xAI URLs.
- The provider onboarding service stores access, refresh and ID tokens through the existing encrypted path. The autologin onboarding marker is updated only after successful persistence and only while the attempt remains owned.
- Unit tests cover solver polling, direct success, browser fallback, credential rejection, cancellation and secret hygiene. Live acceptance remains a separate requirement and requires a configured valid key.
