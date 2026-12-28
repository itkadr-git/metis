# Metis candidate identity

See the [candidate packaging requirements](spec.md#requirement-metis-candidate-packaging-checks-the-declared-version) and [local Docker workflow](../../../docs/deployment/docker.md).

An image name can differ from the version compiled into the dashboard and served in HTTP headers. For example, six fields at `1.27.0-rc.1` agree with each other but are wrong for a `v1.31.0-rc.1` build. The explicit target is the independent check. `uv.lock` may spell that same candidate `1.31.0rc1`.

The local image build uses a commit archive so untracked data and build products stay outside the context. The revision label distinguishes builds within one train. Correct mismatched package fields before building, and compare the candidate's header, runtime API and footer before requesting a rollout. Publishing a release or updating an alias is a separate operation.
