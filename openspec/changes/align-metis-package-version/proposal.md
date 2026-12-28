# Proposal

## Why

The Metis 1.31 image label and the version returned by the application disagree. The dashboard also consults the upstream project's releases rather than Metis releases.

## What Changes

- Synchronize the six package fields for the existing 1.31.0-rc.1 train and check the declared version before candidate packaging.
- Check the runtime endpoint, version header and compiled dashboard fallback together.
- Restrict update checks and release links to stable releases of `itkadr-git/metis`. A failed private-repository lookup leaves the running version visible.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `release-management`: verify a declared package version independently of the files being built.
- `outbound-http-clients`: check the Metis release feed without following redirects or advertising prereleases.
- `frontend-architecture`: show the packaged version on failure and use the Metis release link.

## Impact

Release metadata and packaging checks, runtime status, dashboard version display, local smoke tests and operator documentation. No release tag, registry publish or deployment action.
