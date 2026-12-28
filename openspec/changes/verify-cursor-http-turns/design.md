## Context

The HTTP adapter starts a fresh Agent v1 Run per request. With `[user, assistant, user, function_call, function_call_output]`, it currently removes the second user message from history and sends it as the action after the result. The previous test only returned results together with a fresh user message.

## Goals / Non-Goals

- Preserve the ordered transcript for a result-only follow-up on both Responses routes. Keep explicit follow-up instructions and existing validation.
- Verify delivery, isolation and cleanup at HTTP and Connect boundaries. No new transport, checkpoint store, retries or change to Codex routing.

## Decisions

- Adapt the pinned donor's [full-history branch](https://github.com/enderzcx/cursor-agent2api/blob/50b6a160fbc7bdb94330c3fc2b85292e9bd87616/cursoragentv1/translate.go#L295-L304) and [continuation action](https://github.com/enderzcx/cursor-agent2api/blob/50b6a160fbc7bdb94330c3fc2b85292e9bd87616/cursoragentv1/full_history.go#L14) to Metis Responses input. A terminal result stays in history with its originating user turn. Send the fixed continuation as the action, separate from the caller's instructions. Resume would require a retained checkpoint. Otherwise keep current user-action selection.
- Keep matching call IDs within each supplied transcript. Neither an equal prompt nor a call ID selects a prior upstream stream. Reusing an opaque result from another request without its call is invalid.
- Use a local peer that reads the actual request context and ordered KV replies and derives its reply from the result. Exercise disconnect during opening and after a streamed delta, checking release, attribution and retry independently.

## Risks / Trade-offs

The extra history entry counts against existing wire limits. A peer can verify bytes and settlement, not a provider's next decision to call a tool or its billed usage. Live checks follow the approved package rollout. Rollback is a revert of this isolated change.
