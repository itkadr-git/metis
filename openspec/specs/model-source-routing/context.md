# Model Source Routing — Context

## Purpose

Capability-based routing and accounting for OpenAI-compatible model sources,
including field-preserving embeddings forwarding.

This capability keeps source selection separate from subscription-account
routing: embeddings traffic is served only by sources that declare the
embeddings capability, while Responses/chat/audio continue to use their own
capability gates. Field presence (including explicit nulls) is preserved on
embeddings forwards so compatible sources see the same payload shape the
client sent.

## Grok discovery and Responses ownership

The `grok/` prefix belongs to the Grok subscription channel. A same-name
entry from a generic endpoint must not intercept Responses requests, including
when the key is assigned only to that endpoint. Discovery uses the
[managed inventory](../grok-model-source/spec.md) and [public catalog](../model-catalog-compat/spec.md).
The dispatcher checks grants again when selecting an account: a grant may
expire between discovering the model and submitting a request.

WebSocket recognizes a Grok candidate before querying the catalog. A fresh
connection signals `model_source_requires_http_transport`; on an already
connected subscription socket the same guard fails just that turn and releases
its reservation. HTTP lookup failures report `503 model_source_lookup_unavailable`.
The error omits source IDs, query text and database details. Normal unknown,
forbidden and disabled models retain their separate verdicts. For a live,
assigned source, remote compact returns `400 compaction_unsupported`. Chat
Completions returns `400 model_source_chat_unsupported` and points to
`/v1/responses` for both messages and Responses-style input.

## Grok response formats

`POST /v1/responses` defaults to JSON. `POST /backend-api/codex/responses`
defaults to SSE. Both accept an explicit `stream` boolean. For example,
`{"model":"grok/example","input":"Hello","stream":false}` requests one
JSON object for the public model `grok/example`. Send the full input on each
turn. Previous response IDs, remote `conversation` handles and uploaded file
references are refused.

Both formats require a streaming-capable source. The upstream receives one
streaming request with the mapped model ID, while clients see the public ID.
If terminal output is empty, indexed items supply the final output, with a
16 MiB budget for retained frames. Deltas are not concatenated. A completed
or incomplete terminal is required for JSON; an incomplete response retains
its reason. A pending acknowledgement followed by EOF is a truncation. An
application failure or a missing terminal releases the reservation. A limited
key also requires actual usage on a JSON response. A client disconnect while
waiting for that object does not count buffered deltas as delivered content.
Public frames use strict UTF-8 JSON before settlement. When an application
failure includes usage or timing data, the request row records those numbers
while the client receives only a fixed error.

## Grok failure terminals

The adapter inspects the structured error on `response.failed`, a nested `error`, or a flat error event before redaction. A recognized rejection uses a fixed public mapping. If there is no code, an integer HTTP status in the error detail can identify the class. Unknown codes, local tool refusals and message text cannot trigger account penalties. The log still records HTTP 200 for failures conveyed in a successful streaming transport.

For public requests the lease remains exclusive while the dispatch handles the key reservation. Failure health then follows the existing cooldown or conditional reauthorization policy. A client closing on the failure terminal cannot erase the observed rejection. A client departure before that terminal releases the lease without a penalty.

When a key release fails, one immediate idempotent fallback has to confirm release before the health update. If both attempts fail, the claim returns neutrally and the existing tracked stream-reservation cleanup owns retries. Cleanup can restore the key limit, but cannot apply a late health change.

## Grok reasoning ownership

A top-level `reasoning` item with `encrypted_content` is tied to the account
and grant that returned it. The worker observes completed output items and
terminal output, then publishes ownership only on successful settlement.
The worker retains up to 16,384 scoped digests for 30 minutes from last
successful use. Their scope includes the client key, model permissions,
source, public and upstream model, and explicit conversation when present.
The index stores no raw reasoning or credentials. All supplied blocks must
have a single live owner. Disabling sticky threads leaves this rule in force.

A busy owner returns `503 model_source_busy` with `Retry-After: 1`. An
ineligible owner returns `503 grok_owner_unavailable`. The final eligibility
check also covers a binding that expires during route resolution. A request
with an unknown or conflicting block, including after worker restart or
routing to another worker, returns `400 model_source_continuity_unsupported`.
Resubmit a self-contained history without the unavailable state. References
to stored items, hosted containers, vector stores and MCP state are refused.

## Grok conversations

For authenticated HTTP Responses, the identity comes from `thread-id` within
its process session, then the process session alone (`session_id`, `session-id`,
`x-codex-session-id`, `x-codex-conversation-id`), then `prompt_cache_key`
(or `promptCacheKey`), then `X-Grok-Conv-Id`. A client key is required. The
source cannot override the identity. The provider sees an opaque UUID scoped
to the key row, access policy, source, public model, mapped model and
conversation. JSON and SSE use the same scope.

Without an explicit signal, the worker can match a history that includes
prior model output followed by a user message or function result. It retains
only a bounded window of item digests scoped by the full instructions and
access policy. A unique match requires an identical window or at least four
contiguous items connecting the stored tail to the incoming head. Ordinary
first turns omit the key. A summary or ambiguous match starts a new identity.
The `grok_history` log records `anchor_hit` or `anchor_reset` for eligible
histories. These are local matching outcomes. Only a successfully settled
response can advance its window. Late, failed and cancelled turns cannot
overwrite newer history. The Grok index is local to each worker and separate
from Codex.

With sticky threads enabled, a separate local identifier ranks the last
successful account first among eligible free candidates. Each worker keeps
up to 4096 preferences; successful use renews the configured cache affinity
lifetime. If the account is busy, another eligible account can handle one
stateless turn without moving the preference. A paused or cooled account
cannot win by preference. The cache key is independent of the worker and
selected account. Cache usage comes from provider measurements. Remote
state references still follow the continuity checks before account selection.

## Grok account capacity

On each worker, a Grok account serves one upstream request at a time across
all keys and models. Managed sources also require current model confirmation.
An absent expiry means the provider supplied no expiry; a known expiry in
the past disqualifies even a manually routed account. The separate source
concurrency limit still applies before an API-key reservation.

After resolving egress, the worker checks the selected account in a fresh
transaction before opening the relay. The grant generation, active state,
expiry and managed model support must still match. If access changed,
`503 grok_account_changed` releases the slot and the key reservation. A new
request can select again. A store failure at selection or at the final read
returns `503 model_source_lookup_unavailable` with no upstream status.
A transient catalog outage alone preserves the previously confirmed grant.

When every compatible account is busy, the proxy returns `503 model_source_busy`
with `Retry-After: 1`. A key reservation made before account selection is
released. An empty set of eligible accounts returns `503 grok_no_active_account`.
The worker holds each slot until the upstream transport closes. Closing a
partially read response also finalizes its suspended iterator. Concurrent
close calls share one cleanup operation. A per-lease marker keeps late
cleanup from freeing a slot already in use by another request.

## Grok tool policy and cache comparisons

The Grok projection keeps an explicit `tool_choice: "none"` even when the
model's capabilities remove every hosted tool. A missing forced tool or an
empty permitted set yields `400 grok_tool_choice_unavailable` before key
reservation. Function names match exactly. A disabled invocation in the
provider output ends the response with a failure before the client can act
on it. Unknown subscription tiers do not add search tools.

For scoped conversations the worker compares the effective declarations
against its last successfully settled observation, retaining at most 4096
entries for the configured affinity lifetime. The `grok_tools` diagnostic
reports `first`, `unchanged`, `reordered` or `changed` with input and cached
token counts. Missing or invalid cache counts appear as `unknown`; an
explicit zero appears as `0`. The request log uses the same validated presence
flag for JSON and SSE. Its nullable cached count records only measurements;
the integer fallback belongs to key settlement. See [report aggregation](../report-aggregation/spec.md)
for the handling of older log rows. The comparison uses local digests. The relay
keeps the submitted order and the conversation's independent cache identity.

## Cache observations from source usage

For [compatible sources](spec.md#requirement-compatible-source-logs-preserve-cache-observations), the provider's raw `cached_tokens` belongs to `prompt_tokens_details` in Chat and `input_tokens_details` in Responses. Malformed counts and total-only usage give no observation. A normalized count used during settlement can differ from the journal when the source reports an impossible value. The [report](../reports/spec.md#requirement-weighted-cache-share-and-coverage) weights only observed input.

The Gemini projection follows the `UsageMetadata` fields of [generateContent](https://ai.google.dev/api/generate-content#UsageMetadata). Prompt tokens already include cached input. Additional tool-use prompts count as input; candidate and thought counts make up output. Only a complete snapshot with consistent totals is usable. This translation is independent of [connector availability](../subscription-release-scope/spec.md).

## Gemini project sources

Each [internal Gemini API source](spec.md#requirement-gemini-api-sources-are-scoped-to-a-single-project) has a project-specific lookup ID and uses the fixed API service. A trusted caller supplies the chosen account grant and obtains separate project approval. Explicit setup uses the account's [observed inventory](../account-providers/spec.md#requirement-gemini-model-observations-belong-to-one-authorized-project-grant) to add missing names or reviewed aliases. An existing alias reserves its native model even when disabled. Stored prices and capability choices survive subsequent setup. New mappings default to streaming text, with tools and vision requiring explicit selection.

The [pilot confirmation](spec.md#requirement-gemini-pilot-source-preparation-requires-a-separate-confirmation) maps exactly one model. It uses the owner's verified enrollment generation and a local, revocable authorization for setup only. Catalog discovery alone does not grant setup or spending authority. Unlike trusted bulk configuration, [preparation](spec.md#requirement-gemini-pilot-setup-preserves-existing-client-access) refuses additions to any assigned source: source assignments can expose newly enabled models even without an assignment edit. It preserves disabled entries and existing prices.

The resolver receives an authenticated key ID. It reloads the current credential generation, assignment and model policy together with the selected project's source and account evidence. [Project approval](spec.md#requirement-gemini-project-approval-survives-storage-waits) is checked again after the read session closes and at the end of a setup transaction. Setup resolvers must be local and safe to call under the writer lock. Discovery returns only eligible public names and capabilities. The internal path leaves client registration subject to the [release gate](../subscription-release-scope/spec.md).

The [pilot catalog decision](spec.md#requirement-gemini-pilot-catalog-access-is-a-separate-one-model-decision) is a temporary, worker-local visibility grant. The pilot never adds a source to the ordinary key assignment set: enabling that set can remove access to unrelated providers, and a source assignment covers multiple models. [Private discovery](spec.md#requirement-private-gemini-discovery-rechecks-current-authority) uses a non-mutating bearer review instead of the general cached authentication and limit-reset path, then rechecks the selected key, prepared name, current source mapping and project evidence on every read. This catalog is separate from project spending and generation approval.

[Turn ownership](spec.md#requirement-gemini-turns-belong-to-one-client-key-generation) includes the private generation from key review. Regenerating a key keeps its database ID, so that ID alone cannot separate old signed steps from a replacement credential. For example, when a key changes during model lookup, the next access check withholds the conversation. A fresh request with the same session starts a new local prefix observation. The provider can still report cached input. The original observation and any image proofs expire under their existing bounds.

### Conversation and route attribution

The explicit session belongs to Metis. The [local conversation reference](spec.md#requirement-gemini-conversations-and-selected-accounts-are-separate-local-observations) combines the session with the client key, access scope, selected source and exact model mapping. It replaces generic header-derived session and conversation values in the Gemini dispatch log. No session field is added to the [generateContent request](https://ai.google.dev/api/generate-content#request-body). Provider account selection is a separate, restricted observation. Older accounts without a local reference remain unattributed until a new grant is stored. Signed tool replay still requires its original grant.

### Accounting and replay publication

The [project dispatcher](spec.md#requirement-internal-gemini-project-dispatch-owns-settlement-and-signed-continuations) shares the source capacity and key ledger used by other sources. It admits the actual prepared body under the public model. A USD-limited key requires configured input and output prices up front. The ledger uses the source settlement rate (uncached input when no split is known). The [log valuation](spec.md#requirement-gemini-api-usage-is-measured-separately-from-subscriptions) is stricter: differing cache rates require a reported split. An estimate never supplies measured counts. Logs use the project-specific source ID, not the upstream project name.

The projector checks and encodes the final batch before accounting. It holds that batch through settlement and a fresh grant, lease, permission and history check. Only then can it publish the signed step and final output together. If approval changes during settlement, a confirmed charge remains recorded once and the caller receives a failure. The protocol-only transport used in isolation stages evidence without publishing it.

## Gemini API transport

The internal [project exchange](spec.md#requirement-gemini-api-calls-require-explicit-project-authority) targets the [Gemini API v1beta methods](https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta). A trusted access resolver supplies the current key, source and separately approved API project. The account grant must already have a current model observation. The adapter verifies the same owner and model on the serving pool, sends OAuth authorization and `x-goog-user-project` on both calls and checks `models.get` for the expected name and `generateContent` method. Only the generation call confirms actual permission to run that model. A subscription, successful login or catalog response never authorizes project spending.

The caller resolves egress before opening the exchange, consumes frames under its context manager and owns settlement and signed-step publication. The [bounded response](spec.md#requirement-gemini-transport-shares-one-bounded-outcome) uses `generateContent` for JSON and `streamGenerateContent?alt=sse` for SSE. The request has no provider session ID. Source registration and account onboarding follow the [release scope](../subscription-release-scope/spec.md).

### Provider backoff

The [internal project path](spec.md#requirement-gemini-dispatch-applies-provider-backoff-after-reservation-release) checks pressure before reserving client usage and again before sending model lookup and generation requests. Rate limits and structured quota failures apply across the selected project and native model. A server error applies to the selected account. Numeric HTTP `Retry-After` can lengthen the local delay up to the pool cap. The delay is a local retry policy; the provider controls the actual reset. Provider failure handling keeps the lease until the reservation release is confirmed and the original grant is rechecked. A new task can select an eligible owner; a signed continuation requires its original owner.

## Gemini image input

A stored vision flag permits an [explicit image reading check](spec.md#requirement-gemini-image-reading-requires-scoped-verification). `check_gemini_vision` uses a fresh synthetic PNG and ordinary project approval, limits and settlement. Every admitted check is a warmup; normal traffic reports and conversation prefix comparisons exclude it. A completed answer that misreads the label still uses the client's budget. The probe returns only the outcome or a sanitized error.

Evidence expires after 30 minutes by default, is bounded to 2048 entries per replica and follows the exact grant, project, client access, mapping and successful inventory observation, across sessions. A restart, fresh catalog observation or eviction requires an explicit new check. Discovery never triggers it.

### Internal client catalog

The [operation view](spec.md#requirement-gemini-catalog-views-respect-each-operations-prerequisites) distinguishes disabled input, unsupported output, `check_required`, `checking`, `verified` and `pricing_unavailable`. The action's Russian explanation comes from `unavailable_reason`. For example, enabling a USD limit on `gemini/example` after a successful generation check suppresses generation if the mapping has only text rates. Text and verified reading can still work. Limits on other aliases do not apply. This is a local capability snapshot; actual limits, permissions and provider capacity are checked during dispatch.

`list_gemini_catalog_models` builds an internal Responses view for one project and key. It uses the [existing catalog serializers](../model-catalog-compat/spec.md), including positive context budgets and the streaming-only native list. Managed clients read `protocol: "response"`, `limit.context`, `supports_tool_use` and `modalities.input`. The image-input flag `supports_image_in` follows the same scoped check. `supports_image_generation` and `supports_image_edit` describe the separate Images adapter. The Responses output remains text, with no hosted image tool or previews. The [release gate](../subscription-release-scope/spec.md) keeps project discovery separate from public registration.

## Gemini image output

The internal [generation and edit checks](spec.md#requirement-gemini-image-operations-require-independent-verification) require separate `image_generation` and `image_edit` boolean choices on the mapping. A fixed generation request tests a red square on white. The edit check supplies a red square and checks for blue in its place and a preserved white background. Both use the same scoped lifetime as image reading and count as warmup traffic.

The [image output path](spec.md#requirement-gemini-delivers-one-verified-final-raster) uses [Gemini native image generation](https://ai.google.dev/gemini-api/docs/generate-content/image-generation) with `responseModalities: ["IMAGE"]`. One user turn supplies a prompt and optionally an inline original. A private thought image is never a preview. The final Responses envelope carries one verified file and its usage for the existing Images JSON and SSE translators. The project dispatch accounts once for measured usage, including when a final raster fails decoding.

### Image pricing

An optional [image rate card](spec.md#requirement-gemini-image-operations-use-explicit-modality-pricing) belongs to one project mapping. `image_rates` contains `input_per_1m` (text and image input), `text_output_per_1m` (including thinking), `image_output_per_1m` and optionally `cached_input_per_1m` (otherwise the input rate). Values are USD per million tokens, from 0 to 1,000,000 with up to six decimal places. Check the [provider pricing](https://ai.google.dev/gemini-api/docs/pricing) for the applicable project and model before configuration. No prices are inferred from the model name or pixel count.

Admission uses the existing bounded token budgets at the highest applicable rates, rounding the combined reserve up to a microdollar. For the final cost, `candidatesTokensDetails` must account for the full candidate count when output rates differ. Thinking is additional text output; cached tokens are a subset of the prompt. A missing cache count is acceptable only when it cannot change the cost. The log retains the fractional estimate, and the key is charged once in whole microdollars. A dollar-limited request needs a rate card before dispatch and a usable final valuation before delivery. Token-only usage can remain unpriced.

The internal [Gemini image adapter](spec.md#requirement-gemini-input-images-are-verified-and-scoped) checks the selected source and its vision mapping on both sides of decoding. It accepts inline user images at default detail, keeps PNG, JPEG and WebP bytes and converts GIF frame zero to PNG with the shared bounded decoder. It sends `inlineData` blobs in the original message order. Input media participates in the signed prefix, so a change to an earlier image requires a fresh tool exchange. A later image can be appended normally. Vision is an input capability, independent of image generation and editing.

## Gemini request translation

The internal [request adapter](spec.md#requirement-gemini-requests-preserve-normalized-text-and-signed-history) consumes normalized Responses input. It joins effective instructions and leading developer text, preserves user/model text parts and validates full tool history. Model selection, account, project and delivery mode belong to transport. The body is a detached JSON snapshot, bounded together with instructions and declarations.

The [Google API schema](https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta) defines `functionDeclarations`, `parametersJsonSchema` and the `AUTO`, `NONE` and `ANY` calling modes. A forced function must be declared. The next turn can change selection independently of the signed transcript. Text generation controls include an output limit, sampling values and up to five stop strings. Provider support for sampling controls varies by model. The adapter rejects strict declarations it cannot enforce.

## Gemini response projection

The internal [response projector](spec.md#requirement-gemini-response-projection-has-one-authoritative-outcome) accepts one decoded `generateContent` response or the decoded chunks from `streamGenerateContent`. A finish reason closes the candidate, but a usage trailer or provider error can still follow. The caller signals clean EOF separately. Visible text can arrive before that signal. A failed terminal supersedes any visible prefix. Only validated tool steps are eligible for publication after settlement. The projected response keeps the public model name; provider error messages and opaque parts stay off the client wire.

## Gemini prefix diagnostics

The worker compares the submitted native contents under the scoped conversation and full effective instructions. It stores a bounded digest window for overlap detection and separate ordered and canonical fingerprints of the function declarations. Within an explicit conversation, a [complete short append](spec.md#requirement-gemini-diagnostics-recognize-complete-short-appends) counts as `overlap` when both windows contain the whole submitted history. For example, a question about a previously supplied PNG extends the one-message opening, while replacing that PNG changes the opening. The observer retains a completeness flag alongside the digests. Identical windows and contiguous sliding overlaps of at least four messages retain their usual `overlap` rule. An unrelated window records `reset`; a missing window records `unknown`. A reset is local evidence only. The explicit conversation reference survives compaction.

A completed exchange emits `gemini_prefix` with the history category, schema category and measured input and cached token counts. A missing measurement is `unknown`. Only diagnostic comparison ignores declaration order and object key order. Signed replay compares the exact ordered translated tools, so an equivalent wrapper can continue, but a change to the native schema requires a fresh turn.

## Signed Gemini tool turns

The internal [signed function adapter](spec.md#requirement-gemini-function-steps-preserve-native-parts-and-result-ownership) follows Google's [thought signatures](https://aistudio.google.com/docs/thought-signatures.md?generate-content=true). The first call of each step carries its own signature. Group parallel responses by the issued call IDs and restore native part order, even when two calls use the same name. Provider IDs are optional. A client submits the issued output items in order with one text result per call. The original signed parts stay on the worker.

The [text result adapter](spec.md#requirement-gemini-tool-results-preserve-effective-client-text) supports both Responses client encodings. For example, `[{"type":"input_text","text":"А: "},{"type":"input_text","text":"2"}]` and `"А: 2"` yield identical native text and continuation history. An explicit `[]` represents empty text. A missing result or a mixed array with media fails before dispatch so that the model never receives a partial result. Existing part and serialized history bounds apply.

The caller supplies a current authenticated scope and an explicit conversation. It validates the full transcript before transport and publishes a staged step only after success, with the current grant and access. Worker loss or expiry requires starting a fresh conversation. The signed subset accepts text history, verified user images and completed tool steps; unsupported parts fail locally. See [release scope](../subscription-release-scope/spec.md) for available connectors.

## Grok function parameter regex compatibility

The Grok CLI chat proxy can reject an entire request before sampling when a function parameter regex uses Unicode property escapes. The [wire compatibility requirement](spec.md#grok-function-parameter-schemas-omit-unsupported-unicode-patterns) replaces the affected function schema at the final Grok HTTP boundary, after tool selection and diagnostic comparisons. This applies to declarations in top-level `tools`, `additional_tools` and `tool_search_output`.

Partial normalization is unsafe: removing a regex under `not` or inside one `oneOf` branch can make the schema stricter, while deleting a `not` can leave references into its subtree dangling. The relaxed structural schema therefore preserves only argument names, types, annotations and object-property structure; composition, negation, references and validation regexes are omitted. Any schema object carrying a reference keyword becomes `{}` so sibling constraints cannot change meaning between JSON Schema drafts. The executing tool remains responsible for enforcing the original argument constraints because the provider-side schema is less restrictive. Unaffected schemas retain their original form.

## Grok attempt and usage provenance

The [account inventory](../grok-auth/context.md) and request details share a local row reference. Validated selection is recorded immediately before relay open, including a rejected open. A route failure or stale grant before that boundary has no attributed attempt. `owner` takes priority over an available soft preference. A busy alternative serves a single turn; an unavailable preference may be replaced after success.

`usageOrigin` identifies the source of the token counts or a successful estimate used to settle a client limit. A failed response can carry observed provider usage even when its reservation is released. Estimates have null measurement fields. This field does not identify a billing plan or an upstream charge.

## Grok and Cursor request cost

The request list and detail view use the stored source-catalog valuation. A dash means the provider usage or applicable rates were insufficient. The cache rate defaults to the input rate. If the two rates differ, the cached count is needed whenever the input is nonzero. Positive amounts below one millionth of a dollar are shown as `<$0.000001`. A zero amount reflects a calculation at the configured rates. Older Grok rows that stored zero before usage provenance was recorded are ambiguous and displayed as unknown.

For [Cursor requests](spec.md#requirement-cursor-request-history-preserves-source-price-availability), the terminal output count takes precedence over accumulated output deltas. Without either, the compatible response still carries its zero fallback, while the journal leaves the measurement and amount unknown. For example, 1,000 input tokens (800 cached) and 5 output tokens at $2, $0.50 and $4 per million regular input, cache reads and output respectively cost $0.00082. Missing cache data makes this example unpriceable. Earlier Cursor zeros with estimated or unavailable usage appear as unknown. Earlier zeros with measured usage cannot reliably be distinguished from explicit zero tariffs, so they are retained.

The reservation's cost override serves key accounting separately. It cannot prove a subscription charge. Existing aggregate totals are sums across records; the per-request availability rule applies in the request log.

## Grok function history and streaming

On each turn, send the complete conversation including every prior function
call and its result. Calls `A`, `B` followed by results `B`, `A` are valid.
The gateway matches exact `call_id` values inside that input. Item IDs and
array positions do not substitute for the call ID. The error
`400 invalid_tool_call_history` points to the normalized input field. The
Grok source cannot override input, instructions, messages, continuity
references, tools, tool choice or the parallel-call preference.

On SSE, the opening item binds the output index to the item's ID. A client
may key its argument accumulator by item ID even if the provider sends only
an index on a later fragment. Metis restores that association from the open
item. After an ambiguous fragment, the affected functions wait for complete
arguments so later fragments cannot get appended to a broken prefix.
Only an identified, completed function can fill in missing item
boundaries. Each response has its own bindings; no deltas are accumulated.

## Cursor source access

In the key editor, select the Cursor source explicitly. Keep any existing sources the key should still use. Restrict models using the public `cursor/<slug>` IDs if required. Clearing the selection revokes access to Cursor. Both HTTP Responses routes check the assignment, and the WebSocket path asks the client to retry over HTTP before processing file or conversation references.

The [routing contract](spec.md) distinguishes configuration from discovery. For example, the key editor can offer a configured `cursor/fast` alias for `alpha` even when its only owner is paused. The client sees that alias once an eligible grant reports `alpha`. A reconnect replaces only that owner's observation. The pool verifies the model and grant again after resolving the route. No operator mapping or client policy is removed when a model disappears from the inventory.

A fresh installation gets the managed source with the first verified inventory. A deleted source leaves a binding with no target; reconnecting does not recreate it. Existing manual configurations remain under operator control. Resolve ambiguous configurations and review disabled aliases in the source editor.

## Gemini Web text

The [text exchange](spec.md#requirement-gemini-web-text-advances-only-confirmed-conversations) sits between a source of decoded snapshots and the shared Responses writer. It runs locally with an injected source. The [profile inventory](../provider-inventory-review/spec.md) records identities separately from authorization and live transport.

For example, `При`, `При`, `Привет` produces the additions `При`, `вет`. A revision of already sent characters cannot be expressed as an addition. A failure ends that reply, leaving the previous confirmed position available for a retry. The full answer comes from the same visible text as the stream. Usage stays unknown when the source supplies no counters.

Each conversation holds a digest of the ordered user and assistant text and a private, immutable set of continuation identifiers. The source receives only the new question and the preceding position. A successful return from the terminal writer acknowledges handoff; buffered delivery commits at collection. A failed write discards the pending position. Independent conversations, new profile generations and client sessions have distinct owners.

The [web client adapter](spec.md#requirement-gemini-web-driver-replies-remain-bound-to-one-authorized-text-turn) takes a prepared client and its owner's access check. Exact model IDs matter because a driver may also resolve a display name or an alias. For example, an alias that points to a different model cannot substitute for a missing ID. The [worker's session registry](spec.md#requirement-managed-gemini-web-turns-share-one-profile-owner) owns the dedicated client after a successful handoff. Direct users of the lower-level adapter still own their clients.

Each attempt gets a separate chat. A final driver result can change when the iterator drains, so the adapter compares the visible reply and the chat position again after closing. The exchange owns at most one pending driver read and uses a separate close deadline. This also covers a consumer leaving during delivery. An imported address alone gives no authority to open a chat.

## Gemini Web images

The [image exchange](spec.md#requirement-gemini-web-delivers-a-single-confirmed-generated-image) uses a fresh chat for each attempt. A single-image edit uploads the verified original in memory. Selecting an earlier picture from chat history could silently return the original when the provider is still processing the edit. The adapter checks the generated collection, the reply identifiers, the owning client and the final chat state before asking the session's media reader for bytes.

For example, the synthetic edit probe changes a red square to blue. An unchanged file fails the exchange. A byte difference alone does not establish a correct edit, so the probe also checks pixels. The Images translator receives only the verified final raster. The caller supplies separate authorization for each operation and confirmation that delivery with unknown usage is permitted. Live activation is separate from this internal contract.

The [default media reader](spec.md#requirement-gemini-web-media-reads-stay-with-the-approved-session) uses the prepared session's streaming interface. For example, an image location may return a short `text/plain` URL, then an `image/png` response. Both requests go to the same approved HTTPS origin. A redirect, non-identity content coding, partial response, ambiguous length or incomplete body fails the exchange. Binary media must carry a PNG, JPEG, WebP or generic octet-stream content type; raster inspection determines the actual output format. The existing 12 MiB binary limit and idle and total deadlines apply.

The session must support bounded streaming and per-request TLS verification, suppress application headers and discard response cookies. Configure cookies with explicit domains. Sessions with automatic retries, debugging, global credentials, URL rewriting or custom curl options are unsuitable. A caller can still supply an explicit bounded reader; both paths use the same final image checks.

## Managed Gemini Web sessions

The [session registry](spec.md#requirement-managed-gemini-web-turns-share-one-profile-owner) accepts a prepared client and the intended organization and profile number. Its [trusted sign-in authority](spec.md#requirement-managed-gemini-web-sessions-require-a-current-client-bound-identity-grant) supplies the verified identity and absolute Unix expiry through a worker-local lookup by client. The authority must keep one immutable grant instance current for that exact client and transport. A reported account status alone cannot identify the user.

On successful handoff the registry assigns a fresh generation and pins the stable, case-sensitive subject to the selected profile for this registry's lifetime. It checks the imported organization, number and normalized address at attachment and before each turn. For example, `Member+WEB@example.org` matches `member+web@example.org`, while `member@example.org` identifies a different address. A replacement grant requires a new handoff, even if its fields match. A detected withdrawal cannot be undone by restoring an earlier object. The issuer remains responsible for authenticating the signed-in user and for durable ownership across worker restarts.

The registry [checks the grant after an access decision and before releasing the slot](spec.md#requirement-managed-gemini-web-sessions-require-a-current-client-bound-identity-grant). For example, an image request can be refused while the sign-in remains valid. The same profile can then serve an authorized text request. If the issuer withdrew the grant during the refusal, restoring it while sending an error cannot revive the old generation. The original error or cancellation still reaches the caller. These checks use only the local lookup; the issuer remains responsible for changes between checks.

For example, while profile 17 streams a text reply, an image request for 17 gets a busy response before opening a chat. Profile 18 can still work. A completed image request leaves the text position intact. Each profile retains up to 32 recently confirmed conversations by caller scope, session and model. An evicted conversation cannot resume from private identifiers supplied by the caller.

The [application lifespan](spec.md#requirement-the-application-owns-the-optional-gemini-web-registry) creates a worker-local registry when `create_app` receives a `GeminiWebPolicy`. The host supplies the trusted grant lookup, operation authorization and unmetered delivery decision. The default application starts no Gemini Web sweep. During an enabled lifespan `app.state.gemini_web_sessions` exposes the registry for internal exchanges. A single worker checks idle grants every minute, waiting for each sweep to finish before scheduling the next. Expiry is also checked on the request path against wall time and a monotonic deadline.

For example, if drain starts during the inventory read for profile 17, the caller keeps its client. Reversible drain prevents new admissions without revoking a valid grant. On exit the application withdraws the registry, wakes the sweep and waits for pending handoffs and client closes within the remaining drain allowance. An in-progress retirement and shutdown share the same close task. A late close stays tracked by the [process shutdown coordinator](../graceful-shutdown/spec.md#requirement-managed-http-client-shutdown-wait-is-bounded). A failed or late shutdown prevents a clean marker. A later lifespan creates a fresh registry.
