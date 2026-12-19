from __future__ import annotations

import contextlib

import pytest

from app.modules.autologin import service as service_module
from app.modules.autologin.service import AutologinClient

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_client_reads_chunked_json_to_eof(monkeypatch):
    raw = b'{"accounts":[{"n":1,"state":"active"}]}'
    chunks = [raw[index : index + 3] for index in range(0, len(raw), 3)]

    class _Content:
        async def read(self, _limit):
            return chunks.pop(0) if chunks else b""

    class _Response:
        status = 200
        content = _Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    class _Session:
        def request(self, *_args, **_kwargs):
            return _Response()

    @contextlib.asynccontextmanager
    async def _lease():
        yield _Session()

    monkeypatch.setattr(service_module, "lease_http_session", _lease)
    result = await AutologinClient("http://connector.test", "test-token").request("GET", "/accounts")
    assert result == {"accounts": [{"n": 1, "state": "active"}]}
