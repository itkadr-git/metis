## Internal backend boundary

The browser sign-in console keeps its current dashboard API and UI. A local backend implements that contract inside Metis; the remote connector remains available only until the local backend reaches live acceptance.

The local root is `<data_dir>/autologin`. A numeric registry owns stable account numbers. Credential JSON is encrypted as one authenticated payload with the existing `TokenEncryptor`; state, queue, and onboarding markers contain no credential values. Atomic replacement and a shared file lock protect file state between the dashboard process and worker processes.

Completed OAuth data is passed as bytes to `AccountsService.import_account`. This reuses Metis identity claims, workspace slots, Fernet token storage, proxy-related status rules, cache invalidation, and usage refresh instead of maintaining a second account importer. The local onboarding marker stores only state, account ID, timestamps, and a bounded error type.

Browser workers retain the existing one-account-at-a-time flow and Chromium agent protocol. Their lifecycle is ported separately so the production connector is not stopped before the internal flow passes offline and live acceptance. Docker/host access is confined to the browser lifecycle boundary and is never exposed through the dashboard API.
