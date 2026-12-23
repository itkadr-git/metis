## Implementation

- [x] Add bounded optional detail to native error events and preserve it in Python transport errors.
- [x] Emit only typed h2, rustls, or std::io causes from Rust and test sensitive-text exclusion.
- [x] Carry the detail through Codex transport errors into request-log metadata without changing public responses.
- [x] Run native Python/Rust tests, lint, type checks, and strict OpenSpec validation.
