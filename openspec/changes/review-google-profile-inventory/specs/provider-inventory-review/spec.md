## Purpose

Let an operator compare the published Google AI profile list with a Gemini account inventory before requesting owner authorization.

## ADDED Requirements

### Requirement: Offline inventory review takes explicit metadata only

`codex-lb gemini-review` SHALL require `--registry` and `--accounts`. Each input MUST be a bounded UTF-8 JSON document from a regular file or, for at most one input, standard input via `-`. The command MUST reject invalid schemas and duplicate JSON keys, read only the supplied metadata, and finish without contacting services, opening a database, changing accounts or writing files.

#### Scenario: An operator provides a registry and a Gemini list

- **WHEN** the registry contains `company_id` and `accounts` with `n`, `account`, `bridge`, `url` and `label`, and the account list uses the Gemini-filtered provider list schema
- **THEN** the review accepts up to 1,000 entries and 1 MiB per document and treats bridge addresses solely as data
- **AND** profile numbers are unique positive integers matching their account numbers

#### Scenario: An input is unsafe or inconsistent

- **WHEN** an input is unreadable, oversized, malformed, contains unexpected fields, conflicting profile numbers, repeated account keys or a different provider
- **THEN** the command exits unsuccessfully with a bounded error identifying the affected input and no partial report or supplied values

### Requirement: Profile hints never establish identity or access

The command SHALL partition every profile number exactly once into unusable label, ambiguous, missing counterpart or candidate for owner review. A candidate MUST have a unique matching email on both sides. A match MUST NOT establish ownership, API project approval, billing consent or serving eligibility. Text and JSON reports SHALL include counts and sorted profile numbers without addresses, account keys, subjects or URLs.

#### Scenario: An address occurs more than once

- **WHEN** multiple source labels or multiple Gemini accounts share a normalized address
- **THEN** every affected profile is listed as ambiguous regardless of account state

#### Scenario: A single match is found

- **WHEN** a label and a stored email differ only in letter case or surrounding spaces
- **THEN** the report groups the candidate by the stored account state for manual verification
- **AND** dots and plus suffixes remain significant

#### Scenario: Labels or email fields are unusable

- **WHEN** a profile label cannot be compared as an email or a target account lacks a usable email
- **THEN** the report separates unusable labels and counts uncomparable target rows, without falling back to names, account keys or profile numbers
