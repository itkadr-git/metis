# Design

## Context

The existing verifier compares six project values but can validate a whole stale train when called without a target. The runtime reads `app.__version__`, the dashboard compiles the package JSON version, and the previous lookup links to an upstream project.

## Goals / Non-Goals

Identify Metis RC builds with the agreed version and immutable source revision. Keep service startup, release publication, stable aliases and owner approvals independent.

## Decisions

- Reuse the standard release-version updater and verifier. Validate a required RC target against a clean tracked tree before the local image build. Pipe the checked commit archive to Docker so ignored local files cannot enter the build. Name the image using the target and SHA; never rely on the image name to set the package version.
- Query GitHub only at the fixed Metis endpoint. Preserve the existing optional credential, timeout, cache and locally known current version. Reject redirects, draft flags and unstable labels. Show a link only to the same repository as the dashboard's official repository button.
- Exercise the real version API and HTTP header in local browser smoke with only the outbound lookup stubbed. Exercise the built fallback separately. Read screenshot fixture versions from the frontend package.

## Risks / Trade-offs

- Private repository access or absence of a stable release can make updates unavailable → retain current release information and use the short failure cache.
- An image can be manually tagged outside the packaging workflow → compare the candidate's actual header and built footer before promotion.

## Migration Plan

Use the existing 1.31.0-rc.1 designation with a distinct source SHA. No schema changes. A branch revert restores the prior implementation. Production deployment and release publication remain separate operator decisions.
