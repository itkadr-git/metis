## Purpose

Define per-account Grok model discovery, managed source provisioning and access boundaries for a subscription source.

## Requirements

### Requirement: Grok model discovery is bounded and scoped to the authorized account

The gateway SHALL use the service route or explicitly allowed direct egress to read a bounded catalog from the fixed endpoint, reject redirects, errors, invalid or empty lists, and deduplicate supported IDs. It SHALL track attempts and last successful inventory separately per provider and account. Stale results MUST NOT replace newer observations. Managed inference SHALL require a current grant with confirmed model support.

#### Scenario: Different account catalogs

- **WHEN** two active accounts return disjoint sets of supported models
- **THEN** each managed model may use only the account with matching support, and deleting an account removes its derived rows

#### Scenario: A late observation loses

- **WHEN** an earlier refresh finishes after a newer refresh or a credential replacement
- **THEN** the stale result cannot change the active inventory or provision its models

#### Scenario: Partial provider failure

- **WHEN** a later refresh fails or returns invalid data
- **THEN** the last successful model snapshot remains and the failed attempt is distinguishable from a successful empty inventory

### Requirement: Catalog discovery uses the existing bounded client export

The Grok serving module SHALL expose the existing bounded `list_grok_models` client function and `GrokModelInfo` type used by onboarding and synchronization. The serving-module export SHALL refer to the same implementations as `app.core.clients.grok`; callers MUST NOT duplicate the catalog transport or parser.

#### Scenario: Stored account enters catalog synchronization

- **WHEN** onboarding calls the serving-module catalog function for a stored Grok account
- **THEN** it invokes the existing bounded client implementation without an attribute error
- **AND** the existing public synchronization route can provision the returned models under the normal ownership and access rules

### Requirement: Grok billing observations are bounded and scoped to the authorized account

During successful catalog synchronization, the gateway SHALL read weekly `GET /v1/billing?format=credits` and monthly `GET /v1/billing` through the same resolved service route or explicitly allowed direct egress as model discovery. Billing discovery SHALL use bounded time and response size, reject redirects and invalid payloads, and MUST NOT perform inference or consume model quota. The gateway SHALL normalize only declared plan, usage, period and balance fields and MUST NOT persist or expose credentials, raw response bodies, request headers or provider error prose.

#### Scenario: Tariff changes are visible after synchronization

- **WHEN** an account's monthly billing response changes from a SuperGrok limit to a SuperGrok Heavy limit
- **THEN** the next successful synchronization stores and exposes the new plan and normalized monthly values for that account
- **AND** another account's plan and usage remain unchanged

#### Scenario: Billing fails after model discovery succeeds

- **WHEN** the model catalog succeeds but both billing windows fail
- **THEN** the catalog refresh and its models remain configured
- **AND** the previous billing snapshot remains available without another OAuth exchange

### Requirement: Billing snapshots preserve successful domains and current ownership

The gateway SHALL store at most one normalized billing snapshot per provider account and SHALL merge newly successful weekly or monthly domains with the corresponding previous domains. A failed or invalid window MUST NOT erase that window's last successful values. A result from a superseded synchronization attempt or credential generation MUST NOT replace current billing state. Billing preview SHALL remain read-only. The provider-account setup control SHALL display the stored plan, available weekly and monthly usage percentages, and partial-window status when those values are present.

#### Scenario: One billing window fails

- **WHEN** a previous snapshot contains weekly and monthly observations and a refresh updates only the weekly window
- **THEN** the new weekly values and previous monthly values are exposed together with an explicit partial-window indication

#### Scenario: A late billing result loses

- **WHEN** an earlier billing refresh finishes after a newer attempt or credential replacement
- **THEN** the stale result cannot change the stored billing snapshot

#### Scenario: Stored observations are exposed safely

- **WHEN** an operator reads provider accounts after synchronization
- **THEN** each Grok `sourceSetup` contains only that account's normalized billing snapshot and observation time
- **AND** a catalog preview does not trigger billing discovery or modify the stored billing snapshot

#### Scenario: The operator sees the synchronized tariff and quota state

- **WHEN** a provider account has a stored plan, weekly and monthly percentages, and a partial-window indication
- **THEN** the setup control shows those values in the operator's selected language without exposing raw billing data

### Requirement: Stored active Grok accounts enter catalog discovery after an upgrade

After application startup, each active stored Grok account with no recorded discovery attempt MUST enter the existing bounded catalog discovery exactly once per account. It MUST use its saved grant and current support, MUST NOT select or replace a manual or disabled source, and MUST preserve the last successful inventory on provider failure. Operator preview and confirmation MUST remain available for configuration changes.

#### Scenario: An account predates the catalog implementation

- **GIVEN** an active stored Grok account has no discovery attempt, model inventory, source binding or managed source
- **WHEN** startup catalog discovery confirms its current grant
- **THEN** the gateway publishes one managed source and its observed models without creating duplicates or assigning a key
- **AND** client catalogs can list only those confirmed models for an explicitly assigned key

#### Scenario: Provider or credential discovery fails

- **WHEN** the initial provider call fails or the saved grant is rejected or superseded
- **THEN** the gateway exposes the failure and the next safe action instead of a configured model list
- **AND** it does not switch to another account or Codex and preserves any existing valid inventory and operator configuration

#### Scenario: Manual source policy exists

- **WHEN** the stored pool contains a manual, conflicting or disabled source or an explicit binding
- **THEN** startup discovery MUST NOT choose a new owner or alter operator settings
- **AND** subsequent manual preview and confirmation retain their access boundaries

### Requirement: Grok source provisioning is idempotent and preserves operator policy

Successful discovery SHALL provision at most one managed Grok source using the pinned endpoint and public `grok/<slug>` IDs mapped to observed upstream IDs. It MUST NOT assign keys, overwrite operator metadata, enable a disabled source or guess among conflicting manual sources. A managed source SHALL require explicit client-key assignment. A retry MUST NOT create duplicates.

#### Scenario: Two simultaneous authorizations

- **WHEN** two accounts complete setup together
- **THEN** there is one managed source with unique mappings and no added key assignments

#### Scenario: Existing configuration

- **WHEN** discovery encounters a manually configured or disabled source
- **THEN** the operator sees its setup state and the configuration is preserved

#### Scenario: A key without an explicit assignment

- **WHEN** an unassigned key requests an automatically provisioned Grok model
- **THEN** selection refuses the request without dispatch to any provider

### Requirement: Operators can preview Grok source reconciliation without writing

`POST /api/provider-accounts/grok/auth/sync/preview` SHALL require dashboard admin and write access. For a saved account it SHALL return a safe plan based on the current grant and source configuration. A preview MUST NOT change accounts, attempts, inventories, mappings, assignments or access policy. Only a ready plan SHALL carry a comparison revision. A stale account, source selection or catalog generation MUST NOT produce an actionable plan.

#### Scenario: An existing account has no source

- **WHEN** an active stored Grok account with no source successfully reads its catalog
- **THEN** the preview proposes creation of the managed source with the observed public names, and repeated previews leave the database untouched

#### Scenario: A configured source has operator mappings

- **WHEN** an observed ID already has a custom name, price or disabled mapping
- **THEN** the preview retains it and proposes only missing models without a public name collision
- **AND** it distinguishes disabled mappings, names not confirmed for this account and public name conflicts

#### Scenario: Source choice is required

- **WHEN** multiple sources exist and no choice was made
- **THEN** the preview returns the candidates without choosing one or calling the provider
- **AND** choosing a compatible source previews only that source and preserves the other candidates

#### Scenario: An unsafe proposal is withheld

- **WHEN** the account or chosen source is inactive, the endpoint configuration is invalid, discovery fails, or current facts change during discovery
- **THEN** the response reports the corresponding safe status without a revision or a writable plan
- **AND** it includes no credentials, raw metadata or provider error body

### Requirement: Operators can apply a reviewed Grok catalog atomically

`POST /api/provider-accounts/grok/auth/sync/apply` SHALL require dashboard admin and write access and a matching account, source and preview revision. It SHALL recheck discovery and current configuration, commit the observation, source selection and missing mappings together, and preserve existing settings and key assignments. A stale or conflicting plan MUST yield `409 grok_preview_changed` without publishing changes.

#### Scenario: Confirm a new or existing source

- **WHEN** an operator confirms a current plan
- **THEN** the gateway creates the proposed source or selects the existing row by ID, preserves custom and disabled mappings and returns current setup
- **AND** replay or concurrent application of that revision creates no duplicate rows

#### Scenario: The plan changed or persistence failed

- **WHEN** the grant, discovery, prior attempt, source configuration or owner changed after preview, or a write fails
- **THEN** the gateway publishes no partial plan and requires fresh review after a conflict

### Requirement: The selected Grok source owns the pool

The gateway SHALL persist one reviewed source choice per provider across requests. Grok setup, sync, discovery and Responses routing SHALL use this choice. Managed access MUST require explicit assignment to that ID and current per-account support. Disabling or deleting the choice MUST NOT grant another source its traffic. Existing manual configurations without a binding SHALL retain legacy routing until explicit adoption.

#### Scenario: A manual source is selected from two candidates

- **WHEN** an operator adopts the second candidate and the first also claims the same public name
- **THEN** only an explicitly assigned key for the second source can list and use the managed model, and the original source IDs and assignments remain intact
- **AND** subsequent account syncs use the selected source

#### Scenario: A selected source is disabled or removed

- **WHEN** the confirmed source is disabled or deleted
- **THEN** neither discovery nor dispatch can silently switch to another source or a Codex account

### Requirement: Managed Grok discovery preserves explicit tool support

A newly provisioned Grok mapping SHALL initialize the combined tools and parallel calls flag only from explicit boolean evidence of parallel function support. Missing, malformed or contradictory declarations MUST NOT opt a model into parallel calls. Repeated discovery MUST preserve an operator's existing mapping.

#### Scenario: An assigned client discovers an explicitly capable model

- **WHEN** a new model advertises parallel function calls and its managed source is assigned to a key
- **THEN** the source, client list, detail and native catalog agree on the enabled capability
- **AND** an unassigned key cannot discover or use it

#### Scenario: Missing evidence and reviewed configuration

- **WHEN** a catalog omits the capability, supplies a string or contradicts parallel support with an explicit tool refusal
- **THEN** new mappings default to disabled tool advertisement
- **AND** synchronizing an existing mapping preserves its operator settings

### Requirement: The managed Grok path works from authorization to client accounting

The gateway SHALL support an explicitly assigned key using the model discovered after a successful device flow, without a manually inserted source. It SHALL retain one source across repeat polls and login renewal, distinguish keys in accounting and cache scope, and reject disabled or revoked access before inference.

#### Scenario: Two clients use the same public name

- **WHEN** assigned clients submit full history and a matching function result over JSON and streaming Responses
- **THEN** each request uses one provider stream and one matching public-model usage record on its own key
- **AND** a WebSocket refusal directs the client to HTTP without invoking either provider
- **AND** revoking one assignment leaves the other client eligible until the source itself is disabled


### Requirement: Operators can probe one explicitly selected Grok account

`POST /api/provider-accounts/grok/probe` SHALL require a dashboard session, admin and write access, and a body containing `accountKey`, `apiKeyId`, `model` (the exact public model) and JSON boolean `confirmed: true`. Before contacting the provider it SHALL verify that the Grok account is active, its source setup is configured for the model, and the active, unexpired key can use exactly that source and model under the existing assignment and model policies.

The probe SHALL request a short reply using one existing Grok serving stream with `stream: true` and `store: false`, pinned to the account and its current credential generation. A missing, changed or unavailable grant MUST NOT fall back to another account, source or Codex. The probe SHALL use the normal serving health settlement and MUST NOT edit client key policy or reserve client usage.

For an accepted probe the API SHALL report `outcome`, `probeId`, `startedAt`, `completedAt`, `publicModel`, `actualModel` (the configured upstream mapping), the stored account `billing` observation if present, and `upstreamResponseId` if available in a safe identifier format. An attempt that fails SHALL report an existing safe `errorCode`. Refused preconditions SHALL use the dashboard error envelope. Neither response SHALL include generated content, request input, tokens, key material, upstream error text, URLs or stack details.

#### Scenario: Explicitly confirmed probe of an eligible account

- **WHEN** a write-enabled dashboard administrator confirms a probe for a configured model and an eligible key
- **THEN** exactly one Grok stream runs for the named credential generation
- **AND** the response reports the outcome and safe metadata only

#### Scenario: Ineligible probe is refused before dispatch

- **WHEN** confirmation is missing or not the boolean `true`, the account is inactive, or the key or model is ineligible
- **THEN** the gateway rejects the request without contacting a provider

#### Scenario: Chosen owner is unavailable or the stream fails

- **WHEN** the chosen grant is unavailable at dispatch or the stream fails
- **THEN** the probe reports an existing safe code without retrying, using another Grok account or calling Codex

### Requirement: Operators can identify Grok models without account support

The dashboard snapshot SHALL compare enabled streaming mappings on the unambiguous enabled managed Grok catalog source against the union of successful observations on active, unexpired, current Grok grants. It SHALL use the mapped upstream ID, independently of client-key policy, occupancy and transient request limits. All overview periods SHALL share the same measurement. Collection and display MUST NOT initiate provider calls, sign-in or configuration changes.

#### Scenario: The last supporting account stops confirming a model

- **WHEN** the last confirming account is paused, removed, expired, loses its grant or successfully synchronizes a catalog excluding the model
- **THEN** the next overview for a permitted operator includes its public alias once in the sorted `summary.pool.grokUnsupportedModels` list
- **AND** the localized panel shows the number and names of affected models separately from account counts and links to `/accounts?provider=grok`

#### Scenario: Another account confirms support or existing evidence remains valid

- **WHEN** at least one current account confirms the mapping, even after a transient synchronization failure
- **THEN** that alias is absent from the warning, and a measured empty list produces no warning

#### Scenario: No applicable managed source

- **WHEN** the catalog owner is missing, unselected among conflicting sources, incompatible or disabled
- **THEN** the overview omits the measurement and the UI accepts its absence, including old snapshots
- **AND** disabled or non-streaming mappings never contribute alerts

#### Scenario: The same snapshot serves different readers

- **WHEN** an overview is read by anyone other than a preset or implicit administrator with full account read, account write and conversation read grants
- **THEN** the field is omitted and cached names and actions are hidden in the UI
- **AND** a permitted reader still receives only public names without upstream identifiers, private metadata, source IDs or account credentials

### Requirement: Operators can distinguish weekly and monthly Grok quota observations

The account row and operator overview SHALL show the stored tariff, used and remaining percentages, available period ends and individual observation times for weekly and monthly Grok quotas. The interface MUST distinguish missing, retained and exhausted values, localize failed window labels and avoid inferring a reset time. Reading either surface MUST NOT start inference or provider synchronization.

#### Scenario: Only one window updates

- **WHEN** a refresh confirms only one quota window
- **THEN** only that window advances its confirmation time and the other retains its prior values and known time across reloads
- **AND** a legacy failed window with no known confirmation time never inherits the newer observation time

#### Scenario: The monthly plan changes or billing fails

- **WHEN** a successful monthly observation changes a known plan to a different known plan
- **THEN** the previous and current plan are visible until the next successful monthly update
- **AND** failure of both billing reads preserves the last good observation and marks it as historical after a newer catalog success

#### Scenario: Quota and period boundaries

- **WHEN** usage is zero, exhausted or unknown
- **THEN** remaining quota is respectively 100%, 0% or unknown, and a negative usage cannot create extra quota
- **AND** calendar dates keep their day, timestamps with offsets use local time and invalid period text is withheld

#### Scenario: A restricted overview is read

- **WHEN** a preset or implicit administrator with full account read, account write and conversation read grants opens any overview period
- **THEN** the snapshot shows up to three recent account observations, the total with observations and a link to the Grok inventory, without account keys, personal identity or monetary balances
- **AND** other readers receive no quota projection and their UI hides any cached copy
