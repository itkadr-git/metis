from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import secrets
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import uuid4

from app.modules.autologin.local.browser import BrowserAgentClient
from app.modules.autologin.local.supervisor import BrowserControlError

logger = logging.getLogger(__name__)

_PORT = 7900
_CAPTCHA_ENV = ("YESCAPTCHA_CLIENT_KEY", "YESCAPTCHA_API_KEY")
_OWNER_LABEL = "io.metis.autologin.owner"
_CONTAINER_ID = re.compile(rb"[0-9a-f]{64}")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_IMAGE = re.compile(r"(?:[a-zA-Z0-9][a-zA-Z0-9._:/-]*@)?sha256:[0-9a-f]{64}")


class ChromiumBrowserFactory:
    """Launch the existing login-browser image on Metis's private Docker bridge."""

    def __init__(
        self,
        image: str,
        *,
        network: str,
        docker_socket: Path = Path("/var/run/docker.sock"),
        startup_timeout: float = 25.0,
        stop_timeout: float = 1.5,
        runtime_data_root: Path | None = None,
        host_data_root: Path | None = None,
        captcha_key: Callable[[], str | None] | None = None,
    ) -> None:
        if not _IMAGE.fullmatch(image):
            raise ValueError("Chromium image must be pinned by SHA-256 digest or image ID")
        if not _NAME.fullmatch(network) or network in {"bridge", "host", "none", "default"}:
            raise ValueError("Chromium requires a private user-defined Docker network")
        if not docker_socket.is_absolute():
            raise ValueError("Docker socket path must be absolute")
        if any(not math.isfinite(value) or value <= 0 for value in (startup_timeout, stop_timeout)):
            raise ValueError("Chromium timeouts must be positive and finite")
        if (runtime_data_root is None) != (host_data_root is None):
            raise ValueError("Chromium data root mapping requires both runtime and host roots")
        if runtime_data_root is not None and host_data_root is not None:
            if not runtime_data_root.is_absolute() or not host_data_root.is_absolute():
                raise ValueError("Chromium data roots must be absolute paths")
            if any(char in str(host_data_root) for char in ',"\r\n'):
                raise ValueError("Chromium host data root must be an absolute bind-mount path")
            self._roots: tuple[Path, Path] | None = (runtime_data_root, host_data_root)
        else:
            self._roots = None
        self._image = image
        self._network = network
        self._captcha_key = captcha_key
        self._docker = ("docker", "--host", f"unix://{docker_socket}")
        self._startup_timeout = startup_timeout
        self._stop_timeout = stop_timeout

    async def start(
        self,
        n: int,
        attempt_id: str,
        profile_dir: Path,
        *,
        allowed_hosts: Sequence[str] | None = None,
    ) -> BrowserAgentClient:
        if type(n) is not int or n < 1 or not attempt_id:
            raise ValueError("Invalid Chromium attempt")
        try:
            profile = _prepare_profile(profile_dir)
        except OSError:
            raise BrowserControlError("Could not prepare Chromium profile") from None
        owner = uuid4().hex
        name = f"metis-login-{n}-{owner}"
        token = secrets.token_urlsafe(32)
        container = _Container(self._docker, owner, self._stop_timeout)
        browser = BrowserAgentClient(
            f"http://{name}:{_PORT}",
            token,
            stopped=container.stopped,
            stop=container.stop,
            allowed_hosts=allowed_hosts,
        )
        args = self._create_args(name, owner, profile, allowed_hosts=allowed_hosts)
        try:
            async with asyncio.timeout(self._startup_timeout):
                stored_captcha_key = self._captcha_key() if self._captcha_key is not None else None
                await container.create(args, token, captcha_key=stored_captcha_key)
                await container.start()
                while not container.stopped.is_set():
                    try:
                        async with asyncio.timeout(5.0):
                            if await browser.wait_ready() and not container.stopped.is_set():
                                return browser
                    except (BrowserControlError, TimeoutError):
                        pass
                    await asyncio.sleep(0.2)
                raise BrowserControlError("Chromium exited before becoming ready")
        except BaseException as exc:
            try:
                await browser.close()
            except BrowserControlError:
                pass
            try:
                await container.stop()
            except BrowserControlError:
                pass
            if isinstance(exc, TimeoutError):
                raise BrowserControlError("Chromium startup timed out") from None
            raise

    async def cleanup_stale(self, n: int) -> bool:
        if type(n) is not int or n < 1:
            raise ValueError("Invalid Chromium record")
        code, stdout = await _docker_command(
            self._docker,
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            f"label={_OWNER_LABEL}",
            "--filter",
            f"name=metis-login-{n}-",
        )
        if code != 0:
            return False
        containers = stdout.splitlines()
        if len(containers) > 8 or any(not _CONTAINER_ID.fullmatch(item) for item in containers):
            return False
        for container_id in containers:
            code, _ = await _docker_command(
                self._docker, "container", "rm", "--force", "--volumes", container_id.decode("ascii")
            )
            if code != 0:
                return False
        return True

    def _create_args(
        self,
        name: str,
        owner: str,
        profile: Path,
        *,
        allowed_hosts: Sequence[str] | None = None,
    ) -> tuple[str, ...]:
        args = (
            "container",
            "create",
            "--pull=never",
            "--rm",
            "--name",
            name,
            "--label",
            f"{_OWNER_LABEL}={owner}",
            "--network",
            self._network,
            "--memory",
            "1200m",
            "--cpus",
            "1.5",
            "--shm-size",
            "256m",
            "--pids-limit",
            "512",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--log-driver",
            "none",
            "--env",
            "LOGIN_TOKEN",
            "--env",
            "LOGIN_START_URL=about:blank",
            "--env",
            "RB_ALLOW_ANY=0",
        )
        if allowed_hosts is not None:
            args += ("--env", f"RB_ALLOWED_HOSTS={','.join(allowed_hosts)}")
        for name in _CAPTCHA_ENV:
            args += ("--env", name)
        return args + (
            "--mount",
            f"type=bind,source={self._host_profile(profile)},target=/profile",
            self._image,
        )

    def _host_profile(self, profile: Path) -> Path:
        roots = self._roots
        if roots is None:
            return profile
        runtime, host = roots
        try:
            relative = profile.relative_to(runtime)
        except ValueError:
            raise ValueError("Chromium profile must stay under the runtime data root") from None
        if ".." in relative.parts:
            raise ValueError("Chromium profile must stay under the runtime data root")
        return host / relative


def _prepare_profile(path: Path) -> Path:
    if not path.is_absolute() or any(char in str(path) for char in ',"\r\n') or path.is_symlink():
        raise ValueError("Chromium profile must be an absolute bind-mount path")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)
    return path


class _Container:
    def __init__(self, docker: tuple[str, ...], owner: str, stop_timeout: float) -> None:
        self.stopped = asyncio.Event()
        self._docker = docker
        self._owner = owner
        self._stop_timeout = stop_timeout
        self._id: bytes | None = None
        self._create_interrupted = False
        self._watcher: asyncio.Task[None] | None = None
        self._cleanup: asyncio.Task[bool] | None = None

    async def create(self, args: tuple[str, ...], token: str, *, captcha_key: str | None = None) -> None:
        try:
            code, stdout = await _docker_command(self._docker, *args, token=token, captcha_key=captcha_key)
        except asyncio.CancelledError:
            self._create_interrupted = True
            raise
        if code != 0 or not _CONTAINER_ID.fullmatch(stdout):
            raise BrowserControlError("Could not create Chromium container")
        self._id = stdout

    async def start(self) -> None:
        assert self._id is not None
        container_id = self._id.decode("ascii")
        code, _ = await _docker_command(self._docker, "container", "start", container_id)
        if code != 0:
            raise BrowserControlError("Could not start Chromium container")
        self._watcher = asyncio.create_task(self._watch(container_id))

    async def stop(self) -> None:
        if self._cleanup is None:
            self._cleanup = asyncio.create_task(self._remove())
        if not await asyncio.shield(self._cleanup):
            raise BrowserControlError("Could not remove Chromium container")

    async def _watch(self, container_id: str) -> None:
        try:
            await _docker_command(self._docker, "container", "wait", container_id)
        except BrowserControlError:
            pass
        self.stopped.set()
        try:
            await self.stop()
        except BrowserControlError:
            pass

    async def _lookup(self) -> bytes | None:
        # A cancelled create can complete on the daemon without replying to the CLI.
        code, stdout = await _docker_command(
            self._docker,
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            f"label={_OWNER_LABEL}={self._owner}",
        )
        if code != 0 or (stdout and not _CONTAINER_ID.fullmatch(stdout)):
            raise BrowserControlError("Could not verify Chromium container ownership")
        return stdout or None

    async def _remove(self) -> bool:
        try:
            async with asyncio.timeout(self._stop_timeout):
                container_id = self._id or await self._lookup()
                if container_id is None and self._create_interrupted:
                    # Give an in-flight daemon create a short window to become visible.
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + self._stop_timeout / 2
                    while container_id is None and loop.time() < deadline:
                        await asyncio.sleep(min(0.1, self._stop_timeout / 4))
                        container_id = await self._lookup()
                if container_id is None:
                    return True
                code, _ = await _docker_command(
                    self._docker, "container", "rm", "--force", "--volumes", container_id.decode("ascii")
                )
                if code == 0 or await self._lookup() is None:
                    return True
        except (BrowserControlError, TimeoutError):
            pass
        finally:
            if self._watcher is not None:
                self._watcher.cancel()
                await asyncio.gather(self._watcher, return_exceptions=True)
            self.stopped.set()
        logger.warning("Could not remove Metis Chromium container (owner %s)", self._owner)
        return False


async def _docker_command(
    docker: tuple[str, ...],
    *args: str,
    token: str | None = None,
    captcha_key: str | None = None,
) -> tuple[int, bytes]:
    env = {"PATH": os.defpath}
    if token is not None:
        if captcha_key:
            env["YESCAPTCHA_CLIENT_KEY"] = captcha_key
        else:
            for name in _CAPTCHA_ENV:
                value = os.environ.get(name)
                if value:
                    env[name] = value
        env["LOGIN_TOKEN"] = token
    try:
        process = await asyncio.create_subprocess_exec(
            *docker,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        try:
            stdout, _ = await process.communicate()
        except asyncio.CancelledError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.communicate()
            raise
    except OSError:
        raise BrowserControlError("Could not execute Chromium container operation") from None
    assert process.returncode is not None
    return process.returncode, stdout.strip()
