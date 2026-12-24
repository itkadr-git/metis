# Harden provider migration replay

Seven migration tests fail during legacy schema replay because recent provider revisions recreate existing tables, columns and the Grok attribution index. A separate unit test still expects an older Grok validation message.

Make provider migrations idempotent when the schema already contains their objects, preserve existing data and generated references, and align the validation regression with the current safe error contract. This is required for the full unit baseline and safe upgrades from legacy installations.
