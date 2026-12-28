from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.modules.runtime.service import RuntimeVersionService


def _mock_response(*, status: int = 200, json_data: object = None) -> MagicMock:
    response = MagicMock()
    response.status = status
    response.json = AsyncMock(return_value=json_data)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    return response


def _mock_session(response: MagicMock) -> MagicMock:
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session


@pytest.mark.asyncio
async def test_runtime_version_reports_update_available_for_newer_github_release() -> None:
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data={"tag_name": "v1.20.0"}))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()

    assert status.current_version == "1.19.0"
    assert status.latest_version == "1.20.0"
    assert status.update_available is True
    assert status.source == "github"
    assert status.release_url == "https://github.com/itkadr-git/metis/releases/latest"
    assert session.get.call_args.args == ("https://api.github.com/repos/itkadr-git/metis/releases/latest",)
    assert session.get.call_args.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_runtime_version_does_not_report_update_for_same_release() -> None:
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data={"tag_name": "v1.19.0"}))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()

    assert status.latest_version == "1.19.0"
    assert status.update_available is False


@pytest.mark.asyncio
async def test_runtime_version_reports_stable_release_as_update_for_current_beta() -> None:
    service = RuntimeVersionService(current_version="1.20.0-beta.1", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data={"tag_name": "v1.20.0"}))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()

    assert status.latest_version == "1.20.0"
    assert status.update_available is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"tag_name": "v1.20.0-beta.2"},
        {"tag_name": "v1.31.0-rc.2"},
        {"tag_name": "v1.31.0", "draft": True},
        {"tag_name": "v1.31.0", "prerelease": True},
        {"tag_name": "v1.31.0", "prerelease": "false"},
        {"tag_name": "upstream-diagnostic"},
        {"tag_name": "9" * 5000 + ".1.0"},
    ],
)
async def test_runtime_version_rejects_unpublished_or_invalid_versions(
    payload: dict[str, str | bool], caplog: pytest.LogCaptureFixture
) -> None:
    service = RuntimeVersionService(current_version="1.20.0-beta.1", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data=payload))
    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()
        assert await service.get_version_status() == status
    assert status.current_version == "1.20.0-beta.1"
    assert status.latest_version is None and not status.update_available and status.source is None
    session.get.assert_called_once()
    assert "upstream-diagnostic" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [302, 401, 403, 404])
async def test_runtime_version_redirect_or_private_repo_failure_stays_local(code: int) -> None:
    service = RuntimeVersionService(current_version="1.31.0-rc.1")
    session = _mock_session(_mock_response(status=code, json_data={"tag_name": "v9.0.0"}))
    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()
        assert await service.get_version_status() == status
    assert status.current_version == "1.31.0-rc.1" and not status.update_available
    assert status.latest_version is None and status.release_url == "https://github.com/itkadr-git/metis/releases/latest"
    session.get.assert_called_once()
    assert session.get.call_args.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_runtime_version_degrades_silently_on_github_failure() -> None:
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(status=503, json_data=None))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()

    assert status.current_version == "1.19.0"
    assert status.latest_version is None
    assert status.update_available is False
    assert status.source is None


@pytest.mark.asyncio
async def test_runtime_version_caches_failed_lookup() -> None:
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(status=503, json_data=None))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        first = await service.get_version_status()
        second = await service.get_version_status()

    assert first.update_available is False
    assert second.update_available is False
    session.get.assert_called_once()


@pytest.mark.asyncio
async def test_runtime_version_uses_github_token_when_available(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret")
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data={"tag_name": "v1.20.0"}))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        status = await service.get_version_status()

    assert status.update_available is True
    headers = session.get.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer github-secret"


@pytest.mark.asyncio
async def test_runtime_version_omits_github_token_when_unavailable(monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60)
    session = _mock_session(_mock_response(json_data={"tag_name": "v1.20.0"}))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=session):
        await service.get_version_status()

    headers = session.get.call_args.kwargs["headers"]
    assert "Authorization" not in headers


@pytest.mark.asyncio
async def test_runtime_version_refetches_failed_lookup_after_failure_ttl() -> None:
    service = RuntimeVersionService(current_version="1.19.0", ttl_seconds=60, failure_ttl_seconds=1)
    failed_session = _mock_session(_mock_response(status=503, json_data=None))

    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=failed_session):
        failed = await service.get_version_status()

    assert failed.update_available is False
    service._cached_at = time.monotonic() - 2

    successful_session = _mock_session(_mock_response(json_data={"tag_name": "v1.20.0"}))
    with patch("app.modules.runtime.service.aiohttp.ClientSession", return_value=successful_session):
        recovered = await service.get_version_status()

    assert recovered.latest_version == "1.20.0"
    assert recovered.update_available is True
