# Cursor Agent v1 provenance

The bounded Connect codec in `app/core/clients/cursor_agent_v1/connect.py` and the full-history tool continuation in `app/modules/model_sources/cursor.py` are adapted from:

- Repository: https://github.com/enderzcx/cursor-agent2api
- Revision: `50b6a160fbc7bdb94330c3fc2b85292e9bd87616`
- Sources: `cursoragentv1/connect.go`, `cursoragentv1/server_config.go`, `cursoragentv1/wire.go`, `cursoragentv1/full_history.go`, `cursoragentv1/translate.go`
- License: MIT; see `LICENSE.cursor-agent2api` and `NOTICE.cursor-agent2api`.

The Agent v1 protobuf contract used by later tasks is pinned by that project to:

- Repository: https://github.com/can1357/oh-my-pi
- Revision: `33cc6b9a043a74e00a157e72ca909272796d8461`
- Source: `packages/ai/src/providers/cursor/proto/agent.proto`
- License: MIT; see `LICENSE.oh-my-pi`.

Terminal error messages are intentionally replaced with fixed credential-safe text. Bounded gzip handling and strict stream-final validation are Metis adaptations.
