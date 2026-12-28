## ADDED Requirements

### Requirement: Image request logs use image-tool token counts

For generation and edit requests translated to Responses, the proxy SHALL record the public image model and the terminal `response.tool_usage.image_gen` input, output and cached input counts in the initial request-log row for that attempt. It MUST NOT add or substitute host token counts, reasoning tokens or cache writes. This choice MUST NOT change key settlement or host latency and throughput measurements.

#### Scenario: Host usage differs or is absent
- **WHEN** a collected or streaming Images result reports image usage and the host reports different counts or omits usage
- **THEN** the row SHALL contain the reported image counts, including explicit zeroes, whether the terminal event is the first frame or follows earlier frames
- **AND** the key reservation SHALL settle only once

#### Scenario: Missing image counters
- **WHEN** a terminal response omits some or all image counters but includes host usage
- **THEN** the missing image counters SHALL remain unknown in the log

#### Scenario: Other request types
- **WHEN** an ordinary Responses request includes image tool usage or a native Images request supplies direct usage
- **THEN** the ordinary Responses log SHALL retain its host counters and the native Images log SHALL retain its direct counters
