## Decision

The [Copilot SDK OAuth contract](https://docs.github.com/en/copilot/how-tos/copilot-sdk/set-up-copilot-sdk/github-oauth) covers SDK sessions billed to each authenticated user using an application-authorized grant. The [Copilot REST API](https://docs.github.com/en/rest/copilot) covers management and monitoring. The separate [GitHub Models inference API](https://docs.github.com/en/rest/models/inference) is retired. Leave catalog projection and dispatch unchanged until an upstream contract explicitly supports native inference with the intended authorization and attribution model.
