from __future__ import annotations

import io
import json
import os
import socket
import sys
from pathlib import Path

import pytest
from httpx import AsyncClient

from app import cli
from tests.integration.test_provider_accounts_api import LIST_URL, ONBOARD_URL, _onboard_payload, _set_state

pytestmark = pytest.mark.integration
_BRIDGE = "http://legacy.invalid:8080"


def _profile(n: int, label: str) -> dict[str, object]:
    return {"n": n, "account": n, "bridge": _BRIDGE, "url": f"{_BRIDGE}/acc/{n}", "label": label}


def _registry(*labels: str) -> bytes:
    rows = [_profile(n, label) for n, label in enumerate(labels, 1)]
    return json.dumps({"company_id": "example-company", "accounts": rows[::-1]}).encode()


def _account(key: str, email: str | None, state: str = "active") -> dict[str, object]:
    return {"provider": "gemini", "accountKey": key, "email": email, "state": state}


def _inputs(tmp_path: Path, registry: bytes, accounts: bytes) -> list[str]:
    source = tmp_path / "registry.json"
    target = tmp_path / "accounts.json"
    source.write_bytes(registry)
    target.write_bytes(accounts)
    return ["gemini-review", "--registry", str(source), "--accounts", str(target)]


def test_offline_review_partitions_all_profiles(tmp_path, capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("inventory review must stay offline")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(cli, "_run_server", forbidden)
    labels = [f"profile-{i}@example.org" for i in range(1, 53)]
    labels[:8] = [
        " A@EXAMPLE.ORG ",
        "b@example.org",
        "B@example.org",
        "",
        "human name",
        "c@example.org",
        "a+tag@example.org",
        "a.b@example.org",
    ]
    rows = [
        _account("private-a", "a@example.org", "paused"),
        _account("private-b", "b@example.org"),
        _account("private-c", "c@example.org"),
        _account("private-d", "C@EXAMPLE.ORG", "retired"),
        _account("private-e", "ab@example.org"),
        _account("profile-9@example.org", None) | {"displayName": labels[8], "identitySubject": "private-subject"},
        _account("private-f", labels[9]),
        _account("private-g", labels[10], "reauth_required"),
        _account("private-h", labels[11], "banned"),
        _account("private-i", labels[12], "retired"),
    ]
    args = _inputs(tmp_path, _registry(*labels), json.dumps({"accounts": rows}).encode())
    original = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    cli.main([*args, "--json"])
    result = capsys.readouterr()
    assert result.err == ""
    report = json.loads(result.out)
    assert report["profiles"] == 52 and report["accounts"] == 10 and report["accounts_without_email"] == 1
    expected = {
        "unusable_label": [4, 5],
        "ambiguous": [2, 3, 6],
        "unmatched": [7, 8, 9, *range(14, 53)],
        "review_paused": [1],
        "review_active": [10],
        "review_reauth_required": [11],
        "review_banned": [12],
        "review_retired": [13],
    }
    assert report["groups"] == {name: {"count": len(ids), "profiles": ids} for name, ids in expected.items()}
    cli.main(args)
    text = capsys.readouterr().out
    assert "52" in text and "2, 3, 6" in text and "владельц" in text
    for marker in ("@", "private-", "example-company", _BRIDGE, "human name"):
        assert marker not in result.out + text
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == original


@pytest.mark.parametrize("side", ["registry", "accounts"])
@pytest.mark.parametrize(
    "payload",
    [b"", b"{", b"\xff", b'{"accounts":[],"accounts":[]}', b"x" * (1024**2 + 1)],
    ids=["empty", "broken", "encoding", "duplicate-key", "size"],
)
def test_bad_document_never_looks_like_an_empty_list(tmp_path, side, payload, capsys):
    args = _inputs(tmp_path, _registry("label@example.org"), b'{"accounts": []}')
    (tmp_path / f"{side}.json").write_bytes(payload)
    with pytest.raises(SystemExit) as caught:
        cli.main([*args, "--json"])
    output = capsys.readouterr()
    assert not output.out and side in str(caught.value)
    assert "@" not in str(caught.value) + output.err


@pytest.mark.parametrize("case", ["duplicated", "disagree", "bad_url", "bool", "negative", "string", "extra", "rows"])
def test_rejects_malformed_registry_without_echo(tmp_path, capsys, case):
    row = _profile(1, "private-marker@example.org")
    rows = [row]
    if case == "duplicated":
        rows.append(row)
    elif case == "rows":
        rows = [_profile(i, "private-marker") for i in range(1, 1002)]
    else:
        row.update(
            {
                "disagree": {"account": 2},
                "bad_url": {"url": _BRIDGE + "/acc/2"},
                "bool": {"n": True},
                "negative": {"n": -1},
                "string": {"n": "1"},
                "extra": {"credentials": "private-marker"},
            }[case]
        )
    args = _inputs(tmp_path, json.dumps({"company_id": "test", "accounts": rows}).encode(), b'{"accounts": []}')
    with pytest.raises(SystemExit) as caught:
        cli.main(args)
    output = capsys.readouterr()
    assert "registry" in str(caught.value) and not output.out
    assert "private-marker" not in str(caught.value) + output.err


@pytest.mark.parametrize(
    "case", ["duplicate", "wrong_provider", "blank_key", "unexpected", "invalid_state", "too_many"]
)
def test_requires_filtered_metadata_only(tmp_path, case, capsys):
    entry = _account("private-marker", "x@example.org")
    rows = [entry]
    if case == "duplicate":
        rows.append(entry | {"email": "y@example.org"})
    elif case == "too_many":
        rows = [_account(str(i), None) for i in range(1001)]
    else:
        entry.update(
            {
                "wrong_provider": {"provider": "antigravity"},
                "blank_key": {"accountKey": " "},
                "unexpected": {"accessToken": "private-marker"},
                "invalid_state": {"state": "unknown"},
            }[case]
        )
    args = _inputs(tmp_path, _registry("x@example.org"), json.dumps({"accounts": rows}).encode())
    with pytest.raises(SystemExit) as caught:
        cli.main(args)
    output = capsys.readouterr()
    assert "accounts" in str(caught.value) and not output.out
    assert "private-marker" not in str(caught.value) + output.err


def test_explicit_regular_files_or_one_stdin(tmp_path, monkeypatch, capsys):
    source = _registry(*(f"x{i}@example.org" for i in range(1000))).ljust(1024**2)
    args = _inputs(tmp_path, source, b'{"accounts": []}')
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(source)))
    cli.main(["gemini-review", "--registry", "-", "--accounts", args[-1], "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["groups"]["unmatched"]["count"] == report["profiles"] == 1000
    with pytest.raises(SystemExit):
        cli.main(["gemini-review", "--registry", "-", "--accounts", "-"])
    link = tmp_path / "link"
    link.symlink_to(args[2])
    for path in (link, tmp_path, tmp_path / "missing", Path(os.devnull)):
        with pytest.raises(SystemExit) as caught:
            cli.main(["gemini-review", "--registry", str(path), "--accounts", args[-1]])
        assert "registry" in str(caught.value) and str(path) not in str(caught.value)
    assert not capsys.readouterr().out


@pytest.mark.asyncio
async def test_review_consumes_dashboard_list_without_activation(
    async_client: AsyncClient, tmp_path, monkeypatch, capsys
):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload(email="review@example.org"))
    assert created.status_code == 200
    key = created.json()["account"]["accountKey"]
    assert (await _set_state(async_client, "gemini", key, "paused")).status_code == 200
    query = {"provider": "gemini"}
    listed = await async_client.get(LIST_URL, params=query)
    assert listed.status_code == 200
    path = tmp_path / "registry.json"
    path.write_bytes(_registry("REVIEW@example.org"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(listed.content)))
    cli.main(["gemini-review", "--registry", str(path), "--accounts", "-", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["groups"]["review_paused"] == {"count": 1, "profiles": [1]}
    assert (await async_client.get(LIST_URL, params=query)).json() == listed.json()
    assert (await async_client.get(f"{LIST_URL}/activations", params=query)).json() == {"activations": []}
