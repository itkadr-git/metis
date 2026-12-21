## Decision

The [official API overview](https://cursor.com/docs/api) explicitly distinguishes Cloud Agents and SDK workflows from standalone model inference and chat completions. A successful API-key exchange, IDE login, usage check, or agent model listing does not establish a native inference contract for these credentials. Keep catalog and dispatch unchanged; a future integration requires an official inference contract for third-party use and its documented credential and entitlement rules.
