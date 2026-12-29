# Design

## Context

Grok setup and serving already check an active grant's known deadline. A successful discovery snapshot can outlive that deadline. The pool query only considers lifecycle and the last catalog status.

## Goals / Non-Goals

Use the overview's UTC sample to align the existing recovery count with setup. Retain the current public schema, independent of successful catalog observations. Do not refresh credentials, initiate sign-in, change a lifecycle state or select a source on a dashboard read.

## Decisions

Extend the existing distinct-account query with a third predicate: active and known expiry at or before the overview time. An absent expiry is not evidence that the credential expired. Only an explicit rejection or lifecycle condition can count an inactive row. A separate refresh task or browser session would have side effects and is unnecessary for a known expiry.

## Risks / Trade-offs

The overview is a snapshot. Test a new snapshot across the expiry boundary, overlap of reasons, missing deadlines and paused or unrelated rows. Existing snapshot publication controls when the count updates.
