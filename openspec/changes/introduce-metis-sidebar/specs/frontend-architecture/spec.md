## ADDED Requirements

### Requirement: Operators can choose a responsive Metis workspace

On wide displays the workspace SHALL initially provide a left sidebar. Operators SHALL be able to collapse it to an icon rail, expand it, or select top navigation. A valid local preference SHALL survive reloads. Unavailable storage MUST NOT block navigation. Narrow screens SHALL use a scrollable drawer without changing the saved desktop mode. Layout switches MUST preserve route, filters, page state and permission boundaries.

#### Scenario: An operator needs more room for a table

- **WHEN** an operator collapses the sidebar on a filtered page
- **THEN** the page gains width without a route change, and every visible destination keeps its accessible name and active indication
- **AND** expanding or switching to top navigation works from the keyboard

#### Scenario: A narrow screen opens the menu

- **WHEN** an operator opens the menu, selects a permitted destination or dismisses the drawer
- **THEN** the drawer closes, the content and status bar fit the viewport, and reopening the desktop layout restores its prior mode

#### Scenario: An operator checks which accounts can take traffic

- **WHEN** a dashboard snapshot includes pool counts and nominal capacity
- **THEN** the summary appears above traffic metrics and distinguishes active from routable accounts, reauthentication from recorded expiry, and each quota window
- **AND** the mobile status bar keeps readiness, data freshness and version visible, with routing and last-sync time available on demand

#### Scenario: Browser preferences cannot be stored

- **WHEN** the browser denies access to local storage
- **THEN** the operator can open the dashboard, change layout and access automatic sign-in from Accounts for the current session

## MODIFIED Requirements

### Requirement: Header navigation progressive disclosure

The shell SHALL offer Dashboard, Reports, Accounts, APIs and Settings as direct links subject to permissions. Advanced destinations SHALL be accessible in one interaction on desktop and grouped under Advanced on mobile. Route permissions MUST govern every layout. New destinations default to Advanced unless explicitly designated as core. The legacy firewall route SHALL retain its settings redirect.

#### Scenario: Advanced menu reveals Automations

- **WHEN** a user opens the Advanced menu in the main navigation
- **THEN** an Automations item is revealed
- **AND** activating it navigates to `/automations`

#### Scenario: Automations is not a top-level item

- **WHEN** a user views the main navigation
- **THEN** Dashboard, Reports, Accounts, APIs, and Settings render as top-level links
- **AND** Automations does not render as a top-level link

#### Scenario: Advanced trigger reflects the active route

- **WHEN** the current route is an advanced destination such as `/automations`
- **THEN** the Advanced menu trigger renders in the active state
- **AND** on core routes it renders in the inactive state

#### Scenario: Deep links to advanced destinations keep working

- **WHEN** a user opens `/automations` directly
- **THEN** the Automations page renders

#### Scenario: Legacy firewall route redirects

- **WHEN** a user opens `/firewall`
- **THEN** the app redirects to `/settings`

#### Scenario: Permission-scoped navigation

- **WHEN** the current session lacks account read permission
- **THEN** no navigation layout displays the Accounts link or requests account data for the badge

### Requirement: App header brand links to dashboard

The navigation brand SHALL identify Metis and link to `/dashboard` with visible keyboard focus in each layout. The compact logo SHALL have the same accessible name as the expanded brand.

#### Scenario: Brand click navigates to dashboard

- **WHEN** an operator clicks the Metis brand or presses Enter on the focused brand
- **THEN** the SPA navigates to `/dashboard`

#### Scenario: Brand link is keyboard-accessible

- **WHEN** an operator tabs to the brand and presses Enter
- **THEN** the focus ring is visible and the dashboard opens

#### Scenario: Brand link preserves visual appearance

- **WHEN** the menu changes between sidebar and top navigation
- **THEN** the same Metis mark identifies the home link, with the text visually hidden on the compact rail

### Requirement: Dashboard header shows the total available reset-credit count

The Accounts link SHALL show the sum of available reset credits from the account list in every layout. Totals above 99 SHALL display as `99+`. A zero total or disabled `show_reset_credit_badges` setting SHALL hide the badge.

#### Scenario: Accounts tab shows the summed total
- **WHEN** the current account list totals `available_reset_credits` to `14`
- **THEN** the Accounts nav tab displays a badge with `14`

#### Scenario: Accounts tab caps large totals
- **WHEN** the current account list totals `available_reset_credits` to `120`
- **THEN** the Accounts nav tab displays a badge with `99+`

#### Scenario: Accounts tab hides empty totals
- **WHEN** every account reports `available_reset_credits: 0`
- **THEN** the Accounts nav tab displays no reset-credit badge

#### Scenario: Top navigation reset-credit badge visibility follows settings

- **GIVEN** the settings API returns `show_reset_credit_badges: false`
- **AND** account summaries report available reset credits
- **WHEN** the navigation renders
- **THEN** the Accounts navigation reset-credit badge is absent

### Requirement: Automations page is available from top-level navigation

The SPA MUST expose Automations through Advanced in the shared navigation and route it to `/automations`.

#### Scenario: Open Automations page from header

- **WHEN** an authorized user selects Automations
- **THEN** the SPA opens `/automations` and requests `/api/automations`

### Requirement: Dashboard supports runtime locale selection

The dashboard SHALL use `i18next` and `react-i18next` with `en` (default and fallback), `zh-CN`, `ko`, `ja` and `ru`. It SHALL prefer the `lang` query parameter, then `localStorage` key `codex-lb-language`, then the browser language, persist the selection and set the document `lang`. It SHALL match base tags case-insensitively, accept `-` and `_` regional suffixes and map `zh` to `zh-CN`.

#### Scenario: First visit with a Chinese browser

- **WHEN** a user opens the dashboard for the first time with `navigator.language = "zh-CN"` and no persisted preference
- **THEN** the in-scope surface (header, status-bar labels, auth screens) renders in Simplified Chinese
- **AND** `localStorage` contains `codex-lb-language=zh-CN`

#### Scenario: First visit with an unsupported browser language

- **WHEN** a user opens the dashboard without a language override or saved preference using an unsupported browser language such as `fr-FR`
- **THEN** the in-scope surface renders in English
- **AND** the dashboard does not raise locale-loading errors

#### Scenario: User toggles the language

- **WHEN** the user activates the language switcher in the app header and selects `简体中文`
- **THEN** the in-scope surface re-renders in Simplified Chinese without a full page reload
- **AND** `localStorage.codex-lb-language` is set to `zh-CN`
- **AND** `document.documentElement.lang` is set to `zh-CN`

#### Scenario: Selection persists across reloads

- **WHEN** the user reloads the dashboard after selecting a language
- **THEN** the previously selected language is reapplied before the first paint

#### Scenario: First visit with a Japanese browser

- **WHEN** a user opens the dashboard with browser language `ja-JP` and no language override or saved preference
- **THEN** the dashboard renders in Japanese
- **AND** `localStorage.codex-lb-language` and `document.documentElement.lang` are `ja`

#### Scenario: Japanese is selectable on desktop and mobile

- **WHEN** a user chooses `日本語` from either the desktop or mobile language menu
- **THEN** the current screen re-renders in Japanese without reloading
- **AND** the selected language is saved and applied to the document language
- **AND** the user can switch back to any other supported language

#### Scenario: Saved language and explicit overrides take precedence

- **GIVEN** the browser language is `ja-JP`
- **WHEN** the user has previously selected English and opens the dashboard without a `lang` override
- **THEN** English is used
- **WHEN** the user opens the dashboard with `?lang=ja-JP`
- **THEN** Japanese is used and the saved language becomes `ja`

#### Scenario: Russian filters on a regional browser

- **WHEN** a browser with `ru-RU` opens the dashboard with no override or saved preference
- **THEN** the document language is `ru` and the selected period is shown in Russian
- **AND** changing the period sends the original API timeframe identifier
