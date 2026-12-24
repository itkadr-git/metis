## 1. Grok tool schema compatibility

- [x] 1.1 Cover outbound Grok dispatch with a regression for Unicode patterns and immutable request data.
- [x] 1.2 Normalize the incompatible patterns at the Grok HTTP client boundary.

- [x] 1.3 Check local reference targets under negation and cover direct, indirect, compatible and cyclic references on both transports.

## 2. Verification and spec sync

- [x] 2.1 Run focused tests and Ruff for the touched Python files.
- [x] 2.2 Sync the canonical requirement and context and validate the change and capability in strict mode.
- [x] 2.3 Repeat the captured Landman payload against live Grok through the changed client without recreating production containers.
