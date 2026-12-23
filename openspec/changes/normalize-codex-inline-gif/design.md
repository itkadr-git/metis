## Decisions

Normalize only inline `input_image` data in subscription requests. Scan for eligible GIF references before invoking a decoder. Restrict decoding to GIF, apply byte and pixel limits before rendering, and bound total work and concurrent decodes. Produce a metadata-free RGBA PNG of frame zero in a worker thread. A successful conversion makes the image eligible for ordinary PNG bridge admission. Reject a malformed GIF or an oversized converted frame before sending a model request. Preserve the existing media rules for other shapes and the provider-specific behavior of external model sources.

Limit each GIF and resulting PNG to the same 5,000,000-byte budget as bridge images. Limit the logical canvas and the expanded first frame to 8,294,400 pixels. Before opening a GIF, skip its global palette and extension sub-blocks to check the first frame extent: the decoder may allocate a disposal buffer while opening the file. Never iterate over later frames. Each request allows up to 32 GIF references, 16,588,800 pixels across unique conversions, and 20,000,000 bytes each for GIF input and PNG output including repeats. Allow two conversions concurrently per event loop.

## Verification

Use synthetic in-memory images, with no live credentials. Check HTTP and WebSocket error envelopes, retained bridge connection, non-streaming and streaming transport, alpha, frame selection, request immutability and recovery after a failed turn. Verify dependency resolution, source types and the adjacent image suites.
