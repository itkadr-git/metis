from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("dockerfile_name", ["Dockerfile", "Dockerfile.distroless"])
def test_copilot_runtime_is_verified_at_build_and_offline_at_runtime(dockerfile_name: str) -> None:
    dockerfile = (_REPO_ROOT / dockerfile_name).read_text(encoding="utf-8")

    assert "FROM python-build AS copilot-runtime-build" in dockerfile
    assert "python -m copilot download-runtime --in-process" in dockerfile
    assert "get_cached_cli_path" in dockerfile
    assert "COPY --from=copilot-runtime-build /opt/copilot /opt/copilot" in dockerfile

    runtime = dockerfile.rsplit(" AS runtime", maxsplit=1)[1]
    assert "COPILOT_CLI_PATH=/opt/copilot/copilot" in runtime
    assert "COPILOT_SKIP_CLI_DOWNLOAD=1" in runtime
    assert "download-runtime" not in runtime
