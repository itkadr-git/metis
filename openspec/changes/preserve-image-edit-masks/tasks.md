## 1. Reproduce

- [x] 1.1 Exercise multipart and native JSON edits with a transparent PNG mask and capture the forwarded HTTP bodies.
- [x] 1.2 Cover malformed masks, upstream refusal and the one-dispatch accounting contract.

## 2. Implement and verify

- [x] 2.1 Preserve the original prompt and use one dedicated mask field on each transport.
- [x] 2.2 Validate mask shape and image compatibility before charging a request.
- [x] 2.3a Check request traces and reflected HTTP rejections for image data on both routes.
- [x] 2.3b Check error events received after a stream opens.
- [x] 2.3 Verify the affected handlers, wire payloads, PNG alpha, source order, settlement and cleanup.
- [x] 2.4 Sync the specification, context and client documentation and check the candidate.
