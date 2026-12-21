## ADDED Requirements

### Requirement: Fresh ChatGPT browsers navigate to the sign-in entry point

When the first ChatGPT autologin decision sees `about:blank`, `chrome://newtab/`, or Chromium's observed `https://start.duckduckgo.com/` start page, the flow SHALL navigate to the existing ChatGPT login URL. A recognized initial sign-in page SHALL keep its existing action, and this rule SHALL NOT add retries for later unknown pages.

#### Scenario: Blank browser starts sign-in

- **GIVEN** a newly launched browser showing `about:blank`
- **WHEN** the ChatGPT flow makes its first decision
- **THEN** it navigates to the existing ChatGPT login URL

#### Scenario: Chromium new tab starts sign-in

- **GIVEN** a newly launched browser showing `chrome://newtab/`
- **WHEN** the ChatGPT flow makes its first decision
- **THEN** it navigates to the existing ChatGPT login URL

#### Scenario: Chromium start page starts sign-in

- **GIVEN** the browser showing Chromium's observed DuckDuckGo start page
- **WHEN** the ChatGPT flow makes its first decision
- **THEN** it navigates to the existing ChatGPT login URL

#### Scenario: Known initial page is preserved

- **GIVEN** a recognized initial email form
- **WHEN** the ChatGPT flow makes its first decision
- **THEN** it performs the existing email action without an additional navigation
