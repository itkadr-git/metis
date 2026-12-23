## 1. Reproduce

- [x] 1.1 Exercise Grok JSON and SSE with missing, zero, partial, positive and cache-dependent prices, then inspect history and key limits.
- [x] 1.2 Cover rows without observed usage, ambiguous historical zero and very small positive amounts.

## 2. Implement

- [x] 2.1 Preserve nullable catalog valuation separately from settlement and avoid cross-provider repricing on read.
- [x] 2.2 Show cost and its meaning in the request list and details, keeping the full amount inside default and manually narrowed columns.

## 3. Verify

- [x] 3.1 Check the HTTP and dashboard paths, existing source and subscription behavior and the browser build.
- [x] 3.2 Sync canonical requirements and context and validate OpenSpec.
