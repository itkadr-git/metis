# Design

## Context

The first source header establishes dimensions but decoding errors can occur later. The PNG reader can finish verification at the IEND identifier without reading its checksum. The existing result decoder additionally checks the full end chunk and loads pixels.

## Goals / Non-Goals

Validate the image pair defining the edit region before reservation, retaining the original bytes. Keep unrelated references, unmasked requests and provider selection outside this change.

## Decisions

- Expose dimensions from the existing raster decoder and preserve its format and pixel-count interface for existing consumers. Load each raster within the existing bounded worker; release the source before decoding mask alpha.
- Share the PNG end and chunk checks with mask validation. Keep format, dimensions, transparency and alpha checks specific to masks. Avoid converting the actual uploads or storing a second image.
- Reject input failures as local errors and use the existing bounded messages and route observation.

## Risks / Trade-offs

- Decoding the source costs more than reading its header. Apply the same pixel bound before loading source pixels and keep the shared concurrency limit.
- A valid upload could regress through normalization. Exercise the API with an HTTP compositor and compare source order, mask bytes, edited pixels and settlement.
