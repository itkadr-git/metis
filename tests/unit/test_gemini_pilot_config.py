import json
import re
import time
from pathlib import Path

import pytest

from app import cli, gemini_pilot
from app.core.auth.dashboard_mode import DashboardAuthMode
from app.core.config import settings as settings_module
from app.gemini_pilot import main
from tests.fixtures.fake_idp import CLIENT_SECRET

pytestmark = pytest.mark.unit


@pytest.fixture
def config() -> dict[str, object]:
    return {
        "clientId": "fixture.apps.googleusercontent.com",
        "clientSecret": CLIENT_SECRET,
        "redirectUri": "https://metis.example.org/api/provider-accounts/gemini/auth/callback",
        "operatorId": "pilot-admin",
        "subject": "verified-owner",
        "project": "selected-project",
        "label": "Рабочая группа",
        "billing": "free_tier",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
        "expiresAt": int(time.time()) + 3600,
        "egress": "default_pool",
    }


def _json(config: dict[str, object]) -> str:
    return json.dumps(config, ensure_ascii=False)


def _write(path: Path, text: str) -> Path:
    path.touch(mode=0o600, exist_ok=False)
    path.chmod(0o600)
    path.write_text(text, encoding="utf-8")
    return path


def _rejection(path: Path | str, config: dict[str, object], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exc:
        main(["check", "--config", str(path)])

    message = str(exc.value)
    _assert_private_diagnostic(message, path, config, capsys)
    return message


def _assert_private_diagnostic(
    message: str, path: Path | str, config: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = capsys.readouterr()
    private_values = [
        config[key] for key in ("clientId", "clientSecret", "redirectUri", "operatorId", "subject", "project", "label")
    ]
    path_values = (str(path), str(path.parent), path.name) if isinstance(path, Path) else (path,)
    for value in (*private_values, *path_values, "gemini-2.5-flash", "gemini-2.5-pro"):
        for channel in (message, out, err):
            assert str(value) not in channel
    assert len(message.splitlines()) == 1
    assert re.search(r"[А-Яа-яЁё]", message)


@pytest.fixture
def fixed_error(tmp_path: Path, config: dict[str, object], capsys: pytest.CaptureFixture[str]) -> str:
    return _rejection(tmp_path / "missing-pilot.json", config, capsys)


@pytest.mark.parametrize("billing,egress", [("free_tier", "default_pool"), ("paid_api", "direct")])
def test_check_reports_only_status_billing_and_count(
    tmp_path: Path,
    config: dict[str, object],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    billing: str,
    egress: str,
) -> None:
    monkeypatch.setattr(settings_module, "get_settings", lambda: pytest.fail("check read deployment settings"))
    monkeypatch.setattr(gemini_pilot, "_store_issue", _unexpected_store_check)
    config.update(billing=billing, egress=egress)
    path = _write(tmp_path / "pilot.json", _json(config))

    main(["check", "--config", str(path)])

    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report == {"status": "valid", "billing": billing, "models": 2}
    assert type(report["models"]) is int
    assert err == ""


@pytest.mark.parametrize(
    "field,value",
    [
        pytest.param("unexpected", True, id="unknown-field"),
        pytest.param("allowReconnect", "true", id="renewal-string"),
        pytest.param("allowReconnect", 1, id="renewal-number"),
        pytest.param("allowReconnect", None, id="renewal-null"),
        pytest.param("clientId", [], id="wrong-client-id-type"),
        pytest.param("clientSecret", None, id="null-secret"),
        pytest.param("models", "gemini-2.5-flash", id="models-string"),
        pytest.param("models", [1], id="model-number"),
        pytest.param("expiresAt", True, id="boolean-expiry"),
        pytest.param("operatorId", " pilot-admin", id="leading-space"),
        pytest.param("label", "Рабочая группа ", id="trailing-space"),
        pytest.param("models", ["gemini-2.5-flash "], id="model-trailing-space"),
        pytest.param("operatorId", "pilot-*", id="operator-mask"),
        pytest.param("subject", "verified-*", id="subject-mask"),
        pytest.param("models", ["models/gemini-2.5-flash"], id="model-slash"),
        pytest.param("models", ["gemini-2.5-flash"] * 2, id="repeated-model"),
        pytest.param("billing", "unknown", id="unknown-billing"),
        pytest.param("egress", "unknown", id="unknown-egress"),
        pytest.param(
            "redirectUri",
            "http://metis.example.org/api/provider-accounts/gemini/auth/callback",
            id="insecure-redirect",
        ),
        pytest.param("redirectUri", "https://metis.example.org/wrong-callback", id="wrong-callback-path"),
    ],
)
def test_check_rejects_invalid_fields(tmp_path, config, capsys, fixed_error, field, value):
    path = _write(tmp_path / "invalid-field.json", _json({**config, field: value}))

    assert _rejection(path, config, capsys) == fixed_error


@pytest.mark.parametrize("field", ["billing", "egress"])
def test_check_rejects_missing_required_fields(tmp_path, config, capsys, fixed_error, field):
    path = _write(tmp_path / "missing-field.json", _json({k: v for k, v in config.items() if k != field}))

    assert _rejection(path, config, capsys) == fixed_error


@pytest.mark.parametrize("offset", [-3600, 0, 86460], ids=["expired", "zero-ttl", "ttl-too-long"])
def test_check_rejects_invalid_ttl(tmp_path, config, capsys, fixed_error, offset):
    path = _write(tmp_path / "bad-ttl.json", _json({**config, "expiresAt": int(time.time()) + offset}))

    assert _rejection(path, config, capsys) == fixed_error


@pytest.mark.parametrize("field", ["label", "models"])
@pytest.mark.parametrize("private_key", ["clientId", "clientSecret", "operatorId", "subject", "project"])
def test_check_rejects_private_values_in_display_fields(tmp_path, config, capsys, fixed_error, field, private_key):
    private_value = config[private_key]
    value = f"Группа {private_value}" if field == "label" else [f"gemini-{private_value}"]
    path = _write(tmp_path / "private-value.json", _json({**config, field: value}))

    assert _rejection(path, config, capsys) == fixed_error


@pytest.mark.parametrize("kind", ["duplicate-key", "oversized", "malformed"])
def test_check_rejects_invalid_json_documents(tmp_path, config, capsys, fixed_error, kind):
    text = _json(config)
    if kind == "duplicate-key":
        text = '{"billing":"free_tier",' + text[1:]
    elif kind == "oversized":
        text = "{" + " " * (16385 - len(text.encode("utf-8"))) + text[1:]
    else:
        text = text[:-1]
    path = _write(tmp_path / "invalid-document.json", text)

    assert _rejection(path, config, capsys) == fixed_error


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "0644"])
def test_check_rejects_unsafe_files(tmp_path, config, capsys, fixed_error, kind):
    path = _write(tmp_path / "pilot.json", _json(config))
    alias = tmp_path / "alias.json"
    if kind == "symlink":
        alias.symlink_to(path)
        path = alias
    elif kind == "hardlink":
        alias.hardlink_to(path)
    else:
        path.chmod(0o644)

    assert _rejection(path, config, capsys) == fixed_error


def test_check_rejects_inline_json(config, capsys, fixed_error):
    assert _rejection(_json(config), config, capsys) == fixed_error


@pytest.mark.parametrize("kind", ["directory-link", "unsafe-parent", "relative", "invalid-host", "port-padding"])
def test_unsafe_path_and_ambiguous_origins_are_rejected(tmp_path, config, capsys, fixed_error, kind):
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    data = dict(config)
    if kind in ("invalid-host", "port-padding"):
        host = "metis..example.org" if kind == "invalid-host" else "metis.example.org:08447"
        data["redirectUri"] = f"https://{host}/api/provider-accounts/gemini/auth/callback"
    path = _write(folder / "pilot.json", _json(data))
    if kind == "directory-link":
        link = tmp_path / "link"
        link.symlink_to(folder, target_is_directory=True)
        path = link / path.name
    elif kind == "unsafe-parent":
        folder.chmod(0o770)
    elif kind == "relative":
        path = path.relative_to(tmp_path)
    assert _rejection(path, config, capsys) == fixed_error


def _unexpected_store_check(_root: Path, _operator: str) -> None:
    pytest.fail("permit or deployment gate reached the store")


@pytest.fixture
def pilot_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> settings_module.Settings:
    root = tmp_path / "gemini-pilot"
    settings = settings_module.Settings.model_construct(
        data_dir=root,
        database_url=f"sqlite+aiosqlite:///{root / 'store.db'}",
        encryption_key_file=root / "encryption.key",
        dashboard_auth_mode=DashboardAuthMode.STANDARD,
        metrics_enabled=False,
        otel_enabled=False,
        autologin_backend="connector",
        autologin_api_base_url=None,
        autologin_api_token_file=None,
        database_migrate_on_startup=False,
        encryption_key_fingerprint_mode="enforce",
        forwarded_allow_ips="127.0.0.1",
        http_responses_session_bridge_instance_ring=[],
    )
    monkeypatch.setattr(settings_module, "get_settings", lambda: settings)
    return settings


@pytest.fixture
def no_pilot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_pilot, "_assemble", lambda *_: pytest.fail("pilot app assembled"))
    monkeypatch.setattr(cli, "_run_server", lambda *a, **kw: pytest.fail("pilot server started"))


@pytest.mark.parametrize("action", ["preflight", "serve"])
@pytest.mark.parametrize(
    "field,value",
    [
        pytest.param("metrics_enabled", True, id="metrics"),
        pytest.param("forwarded_allow_ips", "*", id="forwarded-ips"),
        pytest.param("database_migrate_on_startup", True, id="startup-migrations"),
        pytest.param("database_url", "sqlite+aiosqlite:///ordinary-store.db", id="ordinary-store"),
    ],
)
def test_private_cli_rejects_unsuitable_deployment_before_store_check(
    tmp_path, config, capsys, monkeypatch, pilot_settings, no_pilot_start, action, field, value
):
    path = _write(tmp_path / "approval.json", _json(config))
    monkeypatch.setattr(pilot_settings, field, value)
    monkeypatch.setattr(gemini_pilot, "_store_issue", _unexpected_store_check)

    with pytest.raises(SystemExit, match="gemini-pilot") as exc:
        main([action, "--config", str(path)])

    _assert_private_diagnostic(str(exc.value), path, config, capsys)


@pytest.mark.parametrize("action", ["preflight", "serve"])
def test_private_cli_rejects_store_issue(tmp_path, config, capsys, monkeypatch, pilot_settings, no_pilot_start, action):
    path = _write(tmp_path / "approval.json", _json(config))
    issue = "Проверьте хранилище gemini-pilot."

    def store_issue(root: Path, operator: str) -> str:
        assert root == pilot_settings.data_dir and operator == config["operatorId"]
        return issue

    monkeypatch.setattr(gemini_pilot, "_store_issue", store_issue)
    with pytest.raises(SystemExit) as exc:
        main([action, "--config", str(path)])

    assert str(exc.value) == issue
    _assert_private_diagnostic(str(exc.value), path, config, capsys)


@pytest.mark.parametrize("action", ["preflight", "serve"])
def test_private_cli_rejects_invalid_permit_before_store_check(
    tmp_path, config, capsys, monkeypatch, pilot_settings, no_pilot_start, action
):
    path = _write(tmp_path / "approval.json", _json({**config, "billing": "unknown"}))
    monkeypatch.setattr(gemini_pilot, "_store_issue", _unexpected_store_check)

    with pytest.raises(SystemExit) as exc:
        main([action, "--config", str(path)])

    assert str(exc.value) == gemini_pilot._INVALID
    _assert_private_diagnostic(str(exc.value), path, config, capsys)


@pytest.mark.parametrize("action", ["preflight", "serve"])
def test_private_cli_rejects_permit_revoked_during_store_check(
    tmp_path, config, capsys, monkeypatch, pilot_settings, no_pilot_start, action
):
    path = _write(tmp_path / "approval.json", _json(config))

    def revoke_permit(root: Path, operator: str) -> None:
        assert root == pilot_settings.data_dir and operator == config["operatorId"]
        path.unlink()

    monkeypatch.setattr(gemini_pilot, "_store_issue", revoke_permit)
    with pytest.raises(SystemExit) as exc:
        main([action, "--config", str(path)])

    assert not path.exists()
    assert str(exc.value) == gemini_pilot._INVALID
    _assert_private_diagnostic(str(exc.value), path, config, capsys)


def test_preflight_reports_only_local_checks_billing_and_count(
    tmp_path, config, capsys, monkeypatch, pilot_settings, no_pilot_start
):
    path = _write(tmp_path / "approval.json", _json(config))
    checked = []

    def store_issue(root: Path, operator: str) -> None:
        checked.append((root, operator))

    monkeypatch.setattr(gemini_pilot, "_store_issue", store_issue)
    main(["preflight", "--config", str(path)])

    assert checked == [(pilot_settings.data_dir, config["operatorId"])]
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report == {"status": "local_checks_passed", "billing": "free_tier", "models": 2}
    assert type(report["models"]) is int
    assert err == ""


def test_serve_uses_only_prepared_private_loopback_installation(tmp_path, config, monkeypatch, pilot_settings):
    path = _write(tmp_path / "approval.json", _json(config))
    calls = []

    def store_issue(root: Path, operator: str) -> None:
        assert root == pilot_settings.data_dir and operator == config["operatorId"]

    monkeypatch.setattr(gemini_pilot, "_store_issue", store_issue)
    monkeypatch.setattr(cli, "_run_server", lambda app, **kw: calls.append((app, kw)))
    main(["serve", "--config", str(path)])

    ((app, options),) = calls
    assert app.state.gemini_pilot is not None
    try:
        assert options["host"] == "127.0.0.1" and options["port"] == 2456 and options["proxy_headers"] is False
    finally:
        app.state.gemini_pilot.close()
