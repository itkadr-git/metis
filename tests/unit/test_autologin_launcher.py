from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local import launcher
from app.modules.autologin.local.browser import BrowserAgentClient
from app.modules.autologin.local.launcher import ChromiumBrowserFactory
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.supervisor import (
    BrowserControlError,
    BrowserFactory,
    close_local_autologin_supervisor,
    get_local_autologin_supervisor,
)

_IMAGE = "ghcr.io/example/chatgpt-login@sha256:" + "a" * 64
_CID = "b" * 64
_NETWORK = "metis-browser-private"


class FakeProcess:
    def __init__(self, *, code: int = 0, stdout: bytes = b"", pending: bool = False) -> None:
        self.returncode: int | None = None
        self.code = code
        self.stdout = stdout
        self.finished = asyncio.Event()
        self.killed = False
        if not pending:
            self.finish()

    def finish(self) -> None:
        self.returncode = self.code
        self.finished.set()

    async def communicate(self) -> tuple[bytes, None]:
        await self.finished.wait()
        return self.stdout, None

    def kill(self) -> None:
        self.killed = True
        self.code = -9
        self.finish()


class FakeDocker:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, str]]] = []
        self.processes: dict[str, FakeProcess] = {}
        self.entered = {command: asyncio.Event() for command in ("create", "wait", "rm")}
        self.create_code = self.start_code = 0
        self.pending_create = self.pending_remove = False
        self.present = False
        self.owner = ""

    async def spawn(self, *args: str, stdin: int, stdout: int, stderr: int, env: dict[str, str]) -> FakeProcess:
        assert stdin == stderr == asyncio.subprocess.DEVNULL
        assert stdout == asyncio.subprocess.PIPE
        assert args[:4] == ("docker", "--host", "unix:///var/run/docker.sock", "container")
        self.calls.append((args, env))
        command = args[4]
        if command == "create":
            self.present = True
            self.owner = args[args.index("--label") + 1]
            process = FakeProcess(code=self.create_code, stdout=_CID.encode(), pending=self.pending_create)
        elif command == "start":
            assert args[5:] == (_CID,)
            process = FakeProcess(code=self.start_code)
        elif command == "wait":
            assert args[5:] == (_CID,)
            process = FakeProcess(pending=True)
        elif command == "rm":
            assert args[5:] == ("--force", "--volumes", _CID)
            self.present = False
            process = FakeProcess(pending=self.pending_remove)
        else:
            assert command == "ls"
            assert args[5:] == ("--all", "--quiet", "--no-trunc", "--filter", f"label={self.owner}")
            process = FakeProcess(stdout=_CID.encode() if self.present else b"")
        self.processes[command] = process
        if command in self.entered:
            self.entered[command].set()
        return process

    @property
    def commands(self) -> list[str]:
        return [args[4] for args, _ in self.calls]


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    monkeypatch.delenv("YESCAPTCHA_CLIENT_KEY", raising=False)
    monkeypatch.delenv("YESCAPTCHA_API_KEY", raising=False)
    fake = FakeDocker()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake.spawn)
    return fake


@pytest.fixture
def readiness(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    probes: list[tuple[str, str]] = []

    async def ready(browser: BrowserAgentClient) -> bool:
        probes.append((browser._base_url, browser._token))
        return True

    monkeypatch.setattr(BrowserAgentClient, "wait_ready", ready)
    return probes


@pytest.mark.asyncio
async def test_launch_command_and_idempotent_close(
    docker: FakeDocker, readiness: list[tuple[str, str]], tmp_path: Path
) -> None:
    factory: BrowserFactory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK)
    profile = tmp_path / "Metis account 4" / "profile"
    profile.mkdir(parents=True)
    session_file = profile / "existing-session"
    session_file.touch()
    first_name = first_token = ""
    for _ in range(2):
        browser = await factory.start(4, "arbitrary/attempt ID", profile)
        args, env = docker.calls[-2]
        name = args[args.index("--name") + 1]
        token = env["LOGIN_TOKEN"]
        assert name != first_name and token != first_token
        first_name, first_token = name, token
        assert re.fullmatch(r"metis-login-4-[0-9a-f]{32}", name)
        assert len(token) >= 32 and all(token not in arg for arg in args)
        assert args[-1] == _IMAGE
        assert args[args.index("--network") + 1] == _NETWORK
        assert args[args.index("--mount") + 1] == f"type=bind,source={profile},target=/profile"
        assert set(env) == {"PATH", "LOGIN_TOKEN"}
        assert {"--pull=never", "--rm", "no-new-privileges:true", "LOGIN_TOKEN", "--log-driver"} <= set(args)
        assert "--publish" not in args and "--privileged" not in args
        assert readiness[-1] == (f"http://{name}:7900", token)
        assert profile.stat().st_mode & 0o777 == 0o700
        await docker.entered["wait"].wait()
        await asyncio.gather(browser.close(), browser.close())
        await asyncio.wait_for(browser.wait(), 1)
        assert docker.processes["wait"].killed
        assert not docker.present and session_file.exists()
        docker.entered["wait"].clear()
    assert docker.commands == ["create", "start", "wait", "rm"] * 2
    assert all("LOGIN_TOKEN" not in env for args, env in docker.calls if args[4] != "create")


@pytest.mark.asyncio
async def test_launch_passes_captcha_key_only_through_create_environment(
    docker: FakeDocker,
    readiness: list[tuple[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "test-captcha-key")
    browser = await ChromiumBrowserFactory(_IMAGE, network=_NETWORK).start(1, "attempt", tmp_path / "profile")
    args, env = docker.calls[-2]
    assert env["YESCAPTCHA_CLIENT_KEY"] == "test-captcha-key"
    assert "YESCAPTCHA_CLIENT_KEY" in args
    assert all("test-captcha-key" not in arg for arg in args)
    await docker.entered["wait"].wait()
    await browser.close()
    assert all("YESCAPTCHA_CLIENT_KEY" not in env for args, env in docker.calls if args[4] != "create")


@pytest.mark.asyncio
async def test_launch_prefers_stored_captcha_key_and_hides_it_from_later_commands(
    docker: FakeDocker,
    readiness: list[tuple[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "process-key")
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK, captcha_key=lambda: "stored-key")
    browser = await factory.start(1, "attempt", tmp_path / "profile")
    args, env = docker.calls[-2]
    assert env["YESCAPTCHA_CLIENT_KEY"] == "stored-key"
    assert all("stored-key" not in arg and "process-key" not in arg for arg in args)
    await docker.entered["wait"].wait()
    await browser.close()
    assert all("YESCAPTCHA_CLIENT_KEY" not in env for args, env in docker.calls if args[4] != "create")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["create", "start"])
async def test_startup_failure_removes_only_owned_container(docker: FakeDocker, tmp_path: Path, phase: str) -> None:
    if phase == "create":
        docker.create_code = 1
    else:
        docker.start_code = 1
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK)
    with pytest.raises(BrowserControlError, match=f"Could not {phase} Chromium container"):
        await factory.start(1, "attempt", tmp_path / "profile")
    assert docker.commands == ["create", "ls" if phase == "create" else "start", "rm"]
    assert not docker.present


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["create", "readiness"])
async def test_start_timeout_kills_cli_and_cleans_up(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: str
) -> None:
    async def never_ready(browser: BrowserAgentClient) -> bool:
        await asyncio.Future[None]()
        return False

    monkeypatch.setattr(BrowserAgentClient, "wait_ready", never_ready)
    docker.pending_create = phase == "create"
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK, startup_timeout=0.05)
    with pytest.raises(BrowserControlError, match="startup timed out"):
        await factory.start(1, "attempt", tmp_path / "profile")
    assert docker.commands[-1] == "rm"
    assert docker.processes["create" if phase == "create" else "wait"].killed
    assert not docker.present


@pytest.mark.asyncio
async def test_start_cancellation_reaps_cli_and_container(docker: FakeDocker, tmp_path: Path) -> None:
    docker.pending_create = True
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK)
    task = asyncio.create_task(factory.start(1, "attempt", tmp_path / "profile"))
    await docker.entered["create"].wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert docker.commands == ["create", "ls", "rm"]
    assert docker.processes["create"].killed and not docker.present


@pytest.mark.asyncio
async def test_container_exit_notifies_handle_and_cleans_up(
    docker: FakeDocker, readiness: list[tuple[str, str]], tmp_path: Path
) -> None:
    browser = await ChromiumBrowserFactory(_IMAGE, network=_NETWORK).start(1, "attempt", tmp_path / "profile")
    assert readiness
    await docker.entered["wait"].wait()
    docker.processes["wait"].finish()
    await asyncio.wait_for(browser.wait(), 1)
    await asyncio.wait_for(docker.entered["rm"].wait(), 1)
    await browser.close()
    assert docker.commands.count("rm") == 1 and not docker.present


@pytest.mark.asyncio
async def test_stop_timeout_reaps_owned_processes(
    docker: FakeDocker, readiness: list[tuple[str, str]], tmp_path: Path
) -> None:
    docker.pending_remove = True
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK, stop_timeout=0.05)
    browser = await factory.start(1, "attempt", tmp_path / "profile")
    assert readiness
    await docker.entered["wait"].wait()
    with pytest.raises(BrowserControlError, match="close failed"):
        await browser.close()
    await browser.close()
    assert docker.commands.count("rm") == 1
    assert docker.processes["rm"].killed and docker.processes["wait"].killed


@pytest.mark.asyncio
async def test_cleanup_stale_removes_only_owned_record_containers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    async def command(docker, *args, token=None, captcha_key=None):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            return 0, (_CID + "\n").encode()
        return 0, b""

    monkeypatch.setattr(launcher, "_docker_command", command)
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK)

    assert await factory.cleanup_stale(38) is True
    assert calls[0][:2] == ("container", "ls")
    assert "label=io.metis.autologin.owner" in calls[0]
    assert "name=metis-login-38-" in calls[0]
    assert calls[1] == ("container", "rm", "--force", "--volumes", _CID)


@pytest.mark.asyncio
async def test_cleanup_stale_fails_without_removing_on_docker_error(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    async def command(docker, *args, token=None, captcha_key=None):
        calls.append(args)
        return 1, b""

    monkeypatch.setattr(launcher, "_docker_command", command)
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK)

    assert await factory.cleanup_stale(38) is False
    assert len(calls) == 1


def test_mutable_image_ref_rejected() -> None:
    with pytest.raises(ValueError, match="pinned"):
        ChromiumBrowserFactory("chatgpt-login:1", network=_NETWORK)


def test_data_root_mapping_requires_paired_absolute_roots() -> None:
    with pytest.raises(ValueError, match="both runtime and host"):
        ChromiumBrowserFactory(_IMAGE, network=_NETWORK, runtime_data_root=Path("/data"))
    with pytest.raises(ValueError, match="both runtime and host"):
        ChromiumBrowserFactory(_IMAGE, network=_NETWORK, host_data_root=Path("/srv/landman-data"))
    with pytest.raises(ValueError, match="absolute paths"):
        ChromiumBrowserFactory(
            _IMAGE, network=_NETWORK, runtime_data_root=Path("data"), host_data_root=Path("/srv/landman-data")
        )
    with pytest.raises(ValueError, match="absolute paths"):
        ChromiumBrowserFactory(
            _IMAGE, network=_NETWORK, runtime_data_root=Path("/data"), host_data_root=Path("srv/landman-data")
        )
    with pytest.raises(ValueError, match="bind-mount path"):
        ChromiumBrowserFactory(
            _IMAGE, network=_NETWORK, runtime_data_root=Path("/data"), host_data_root=Path('/srv,"x')
        )


@pytest.mark.asyncio
async def test_launch_maps_runtime_profile_to_host_mount(
    docker: FakeDocker, readiness: list[tuple[str, str]], tmp_path: Path
) -> None:
    runtime_root = tmp_path / "data"
    host_root = Path("/srv/landman-data")
    factory = ChromiumBrowserFactory(_IMAGE, network=_NETWORK, runtime_data_root=runtime_root, host_data_root=host_root)
    profile = runtime_root / "autologin" / "browser" / "acc4" / "profile"
    browser = await factory.start(4, "attempt ID", profile)
    args, _ = docker.calls[-2]
    mount = args[args.index("--mount") + 1]
    assert mount == f"type=bind,source={host_root / 'autologin/browser/acc4/profile'},target=/profile"
    assert str(runtime_root) not in mount
    assert profile.stat().st_mode & 0o777 == 0o700
    await docker.entered["wait"].wait()
    await browser.close()
    assert docker.commands == ["create", "start", "wait", "rm"]


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_path", ["elsewhere/acc1/profile", "data/autologin/../acc2/profile"])
async def test_mapping_rejects_profile_outside_runtime_root(
    docker: FakeDocker, tmp_path: Path, profile_path: str
) -> None:
    factory = ChromiumBrowserFactory(
        _IMAGE, network=_NETWORK, runtime_data_root=tmp_path / "data", host_data_root=Path("/srv/landman-data")
    )
    with pytest.raises(ValueError, match="runtime data root"):
        await factory.start(1, "attempt", tmp_path / profile_path)
    assert docker.calls == []


@pytest.mark.asyncio
async def test_supervisor_configures_launcher_and_full_worker(monkeypatch, tmp_path: Path) -> None:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    monkeypatch.setenv("AUTOLOGIN_BROWSER_IMAGE", _IMAGE)
    monkeypatch.setenv("AUTOLOGIN_BROWSER_NETWORK", _NETWORK)
    monkeypatch.setenv("AUTOLOGIN_BROWSER_HOST_DATA_ROOT", "/srv/landman-data")
    get_settings.cache_clear()
    try:
        supervisor = get_local_autologin_supervisor()
        assert isinstance(supervisor._browser_factory, ChromiumBrowserFactory)
        assert supervisor._browser_factory._roots == (store.root.parent, Path("/srv/landman-data"))
        assert supervisor._browser_factory._captcha_key == store.yescaptcha_key
        assert supervisor._worker_factory is not None
        assert get_local_autologin_supervisor() is supervisor
    finally:
        await close_local_autologin_supervisor()
        get_settings.cache_clear()
