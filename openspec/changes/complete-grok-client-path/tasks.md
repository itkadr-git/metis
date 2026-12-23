## 1. Discovery regressions

- [x] 1.1 Exercise the dashboard, both client formats and path-based retrieval against a stored Grok grant and an empty subscription registry.
- [x] 1.2 Cover assignment, exact allowlists, revocation, expired and replaced grants, disabled models, private metadata and namespace collisions.

## 2. Catalog implementation

- [x] 2.1 Reuse the serving eligibility predicate for a credential-free bulk inventory query.
- [x] 2.2 Publish public names and truthful capabilities through the dedicated Grok projection. Keep every catalog consistent with source permissions and preserve non-Grok behavior.
- [x] 2.3 Prevent discovery and Responses lookup of foreign sources claiming a Grok ID.

## 3. Verification

- [x] 3.1 Sync the two canonical capabilities and context, verify OpenSpec, lint and type checking. Strict change and normal canonical checks passed; the extra strict catalog sweep reports 20 legacy length warnings (21 on base).
- [x] 3.2 Run isolated discovery, serving and neighboring model catalog tests.
- [ ] 3.3 Validate discovery against both real clients on the isolated subscription candidate.

## 4. Conditional key assignments

- [x] 4.1 Reproduce an outdated source replacement and verify concurrency, denial and cache invalidation through the API.
- [x] 4.2 Serialize key assignment writes and enforce optional source-policy preconditions.
- [x] 4.3 Preview assignments, distinguish explicit clear from unchanged, and recover from conflicts in the editor.
- [x] 4.4 Verify server and dashboard behavior, synchronize canonical requirements and validate. The two-tab test against the local API produced 200, 409 and 200 after review, retaining all three sources and the weekly limit.
- [x] 4.5 Reproduce and correct compact editor overflow and check the conflict flow at 320×568, 390×844 and desktop widths.

## 5. Continue from the account

- [x] 5.1 Reproduce the missing handoff after device authorization and from the saved account row.
- [x] 5.2 Show current setup, key eligibility and effective public models; gate key reads and writes by permission.
- [x] 5.3 Reuse the regular key editor for a reviewable draft, keeping existing assignments and model policy.
- [x] 5.4 Check the complete UI path, cancellation, reloading, access restrictions, legacy responses and localized build. Russian Chromium against the local API and synthetic xAI responses: device sign-in, saved row, cancellation, pause during confirmation, save and reload at 320×568, 390×844 and 1440×900. One key update retained the original source, allowlist and weekly limit; the permitted model went from 404 to 200, the excluded one stayed 404.
