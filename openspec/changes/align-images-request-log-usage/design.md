# Design

## Context

Images requests translated into Responses run on a host model. Its `response.usage` may differ from the image tool's usage or be absent. The Images adapter already reads `response.tool_usage.image_gen` for results and key settlement. The stream logger uses the public image model but currently records the host counters.

## Goals / Non-Goals

- Use the image tool's input, output and cached input in the initial log row for each translated Images attempt, including JSON collection and streaming.
- Preserve host timing and throughput measurements, the existing owner of the key reservation, native Images and ordinary Responses behavior.
- No migration, backfill, additional log writes or changes to routing.

## Decisions

- Use the private image log model set by the Images translator as the discriminator. A tool on an ordinary Responses request does not opt it in.
- Extract usage with the adapter's parser when the terminal frame is observed, before handing it to the downstream consumer. Keep counters local to the attempt, without retaining image bytes or looking up a row by response ID.
- Select image counters only at the persistence boundary. Keep explicit zeroes, leave missing values unknown, and omit host reasoning and cache-write counters. Keep host usage available to the stream settlement and latency samplers.

## Risks / Trade-offs

- A late update by response ID could overwrite another key's row and race deferred persistence. A single insert avoids both problems.
- Replacing host usage globally would distort routing samples. Exercise both marked and ordinary streams with deliberately different host and image counts.
- Providers can omit image usage. Unknown is preferable to a plausible but unrelated host count; existing quota-release rules still apply.
