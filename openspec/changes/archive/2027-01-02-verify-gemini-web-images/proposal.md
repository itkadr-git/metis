# Proposal

## Why

The web client combines search images with generated images and may emit intermediate candidates. A finished status or an image MIME type alone does not establish that the reply contains the requested, usable image.

## What Changes

- Add an internal single-image exchange for generation and editing using the selected web client's image tool.
- Require operation-specific access, validate the original and the generated file, and withhold the image until the source closes and settlement and authorization succeed.
- Exercise JSON and streamed Images delivery with synthetic files and interrupted streams.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: constrain the internal Gemini Web image exchange to one verified generated result.

## Impact

Gemini web adapter, image translation and integration tests. The client owner supplies a prepared session, bounded media transport and access and settlement checks. Public activation and the profile inventory are separate.
