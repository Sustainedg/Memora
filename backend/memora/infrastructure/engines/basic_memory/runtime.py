"""Basic Memory runtime lifecycle and the unique process/lock state owner."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import Protocol

import httpx

from memora.application.ports.engine import EngineRuntimePort
from memora.domain.engine import (
    EngineBusyError,
    EngineRuntimeStatus,
    EngineScope,
)
from memora.infrastructure.engines.basic_memory import dialect
from memora.infrastructure.engines.basic_memory.config_store import config_store
from memora.infrastructure.engines.basic_memory.storage import (
    scope_for_storage,
    storage_for_scope,
)
from memora.infrastructure.project_storage import prepare_engine_paths
from memora.infrastructure.runtime.environments import RuntimeSelectionInvalid
from memora.infrastructure.runtime.packages import (
    CandidateEnvironment,
    InstallError,
    Progress,
    install_candidate,
    runtime_python,
)

logger = logging.getLogger(__name__)


class RuntimeStorage(Protocol):
    users_dir: Path
    config_dir: Path
    basic_memory_dir: Path
    engine_start_dir: Path
    log_file: Path
    logs_dir: Path
    placeholder_dir: Path
    runtime_dir: Path
    data_root: Path


ALLOWED_ENGINE_ENV = {
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMP",
    "TEMP",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}


class _StopUnconfirmed(RuntimeError):
    """At least one managed API was not confirmed stopped."""


_BENIGN_TASKKILL_REASONS = (
    "没有此任务的实例在运行",
    "there is no running instance of the task",
)


def _is_benign_taskkill_race(stderr_bytes: bytes) -> bool:
    """Return True only when every taskkill error is 'no running instance'."""
    if not stderr_bytes:
        return False
    text = stderr_bytes.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")
    return _is_benign_taskkill_text(text)


def _is_benign_taskkill_text(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [
        line
        for line in lines
        if line.startswith("错误:") or line.lower().startswith("error:")
    ]
    reasons = [
        line
        for line in lines
        if line.startswith("原因:") or line.lower().startswith("reason:")
    ]
    if not errors or len(errors) != len(reasons):
        return False
    if len(lines) != len(errors) + len(reasons):
        return False
    return all(
        reason.partition(":")[2].strip().lower().removesuffix(".").removesuffix("。")
        in _BENIGN_TASKKILL_REASONS
        for reason in reasons
    )


class BasicMemoryRuntime(EngineRuntimePort):
    """Own every process, lock and maintenance flag for Basic Memory."""

    def __init__(self, data_root: Path | None = None) -> None:
        self._data_root = Path(data_root) if data_root is not None else None
        self._api_processes: dict[Path, asyncio.subprocess.Process] = {}
        self._ports: dict[Path, int] = {}
        self._stop_pending: dict[Path, asyncio.subprocess.Process] = {}
        self._api_locks: dict[Path, asyncio.Lock] = {}
        self._install_lock = asyncio.Lock()
        self._maintenance: set[Path] = set()
        self._index_users: set[Path] = set()
        self._install_requested = False
        self._platform_update = False
        self._switch_maintenance = False
        self._switch_operator: contextvars.ContextVar[bool] = contextvars.ContextVar(
            "engine_switch_operator", default=False
        )
        self._publisher: Callable[[RuntimeStorage], Awaitable[bool]] | None = None
        self.runtime_python = runtime_python

    # ------------------------------------------------------------------
    # EngineRuntimePort
    # ------------------------------------------------------------------
    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    def set_pre_start_hook(
        self, hook: Callable[[EngineScope], Awaitable[bool]] | None
    ) -> None:
        if hook is None:
            self.set_publisher(None)
            return

        async def publisher(storage: RuntimeStorage) -> bool:
            return await hook(scope_for_storage(storage))

        self.set_publisher(publisher)

    def set_publisher(
        self, publisher: Callable[[RuntimeStorage], Awaitable[bool]] | None
    ) -> None:
        self._publisher = publisher

    def is_running(self, scope: EngineScope) -> bool:
        return self.runtime_active(self._storage(scope).engine_start_dir)

    def running_url(self, scope: EngineScope) -> str | None:
        return self.running_runtime_url(self._storage(scope))

    async def ensure_ready(self, scope: EngineScope) -> EngineRuntimeStatus:
        storage = self._storage(scope)
        result = await self.ensure_api_server(storage, storage.data_root)
        reason = result.get("reason")
        text = str(reason) if isinstance(reason, str) else None
        return EngineRuntimeStatus(
            running=bool(result.get("running")),
            installing=text == "Installation in progress",
            maintenance=text
            in {
                "Engine switch maintenance",
                "Index maintenance",
                "Platform update in progress",
            },
            reason=text,
        )

    async def restart(self, scope: EngineScope) -> bool:
        storage = self._storage(scope)
        return await self.restart_workspace(storage, storage.data_root)

    async def stop_all(self) -> None:
        try:
            await self.stop_workspace_apis()
        except _StopUnconfirmed:
            # Lifespan teardown still needs to dispose the database engine.
            logger.warning("Shutdown left an unconfirmed engine process")

    def is_switch_maintenance_active(self) -> bool:
        return self.switch_maintenance_active()

    def is_index_claimed(self, scope: EngineScope) -> bool:
        return self.index_claimed(self._storage(scope).engine_start_dir)

    def claim_index(self, scope_or_home) -> bool:
        home = (
            self._storage(scope_or_home).engine_start_dir
            if isinstance(scope_or_home, EngineScope)
            else scope_or_home
        )
        if (
            self._install_requested
            or self._platform_update
            or self._switch_maintenance
            or home in self._index_users
            or home in self._maintenance
        ):
            return False
        self._index_users.add(home)
        return True

    def release_index(self, scope_or_home) -> None:
        home = (
            self._storage(scope_or_home).engine_start_dir
            if isinstance(scope_or_home, EngineScope)
            else scope_or_home
        )
        self._index_users.discard(home)

    async def is_installed(self) -> bool:
        data_root = self._resolved_data_root()
        try:
            python = self.runtime_python(data_root)
        except (RuntimeSelectionInvalid, OSError):
            return False
        return await asyncio.to_thread(python.exists)

    @asynccontextmanager
    async def maintenance_session(self, scope: EngineScope):
        async with self.index_maintenance(self._storage(scope)):
            yield

    # ------------------------------------------------------------------
    # Legacy manager compatibility API
    # ------------------------------------------------------------------
    def _resolved_data_root(self) -> Path:
        if self._data_root is not None:
            return self._data_root
        from memora.settings import DATA_ROOT

        return DATA_ROOT

    def switch_maintenance_active(self) -> bool:
        """A short engine switch window blocks writes and new engine processes."""
        return self._switch_maintenance

    def enter_switch_maintenance(self) -> None:
        self._switch_maintenance = True

    def leave_switch_maintenance(self) -> None:
        self._switch_maintenance = False

    @contextmanager
    def switch_operator(self) -> Iterator[None]:
        token = self._switch_operator.set(True)
        try:
            yield
        finally:
            self._switch_operator.reset(token)

    def claim_install(self) -> bool:
        if (
            self._install_requested
            or self._index_users
            or self._maintenance
            or self._platform_update
            or self._switch_maintenance
            or self._install_lock.locked()
        ):
            return False
        self._install_requested = True
        return True

    def release_install(self) -> None:
        self._install_requested = False

    def claim_platform_update(self) -> bool:
        if (
            self._platform_update
            or self._install_requested
            or self._index_users
            or self._maintenance
            or self._switch_maintenance
        ):
            return False
        self._platform_update = True
        return True

    def release_platform_update(self) -> None:
        self._platform_update = False

    def index_claimed(self, home: Path) -> bool:
        return home in self._index_users or home in self._maintenance

    def running_engine_keys(self) -> tuple[Path, ...]:
        return tuple(
            key
            for key, process in self._api_processes.items()
            if process is not None and process.returncode is None
        )

    async def terminate_process(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        pid = getattr(process, "pid", None)
        uncertain_tree = False
        if os.name == "nt" and pid is not None:
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                try:
                    code = await asyncio.wait_for(killer.wait(), 10)
                finally:
                    if killer.returncode is None:
                        with suppress(ProcessLookupError):
                            killer.kill()
                        await asyncio.wait_for(killer.wait(), 5)
                benign_race = False
                if code == 255:
                    stderr_pipe = getattr(killer, "stderr", None)
                    stderr_bytes = (
                        await asyncio.wait_for(stderr_pipe.read(), 2)
                        if stderr_pipe is not None
                        else b""
                    )
                    benign_race = _is_benign_taskkill_race(stderr_bytes)
                if code != 0 and not benign_race:
                    logger.warning("Engine tree stop returned %d", code)
                    uncertain_tree = True
                else:
                    await asyncio.wait_for(process.wait(), 5)
                    if process.returncode is not None:
                        return
                    uncertain_tree = True
            except (OSError, TimeoutError) as error:
                logger.warning("Engine tree stop failed (%s)", type(error).__name__)
                uncertain_tree = True
        if process.returncode is not None:
            if uncertain_tree:
                raise _StopUnconfirmed()
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            pass
        finally:
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)

        if uncertain_tree or process.returncode is None:
            raise _StopUnconfirmed()

    def runtime_active(self, home: Path) -> bool:
        key = getattr(home, "engine_start_dir", home)
        process = self._api_processes.get(key)
        return process is not None and process.returncode is None

    def is_running_key(self, key: object) -> bool:
        return self.runtime_active(key)  # type: ignore[arg-type]

    def running_runtime_url(self, home: Path) -> str | None:
        key = getattr(home, "engine_start_dir", home)
        if key in self._stop_pending:
            return None
        process = self._api_processes.get(key)
        port = self._ports.get(key)
        if process is None or process.returncode is not None or port is None:
            return None
        return f"http://127.0.0.1:{port}"

    def running_url_key(self, key: object) -> str | None:
        return self.running_runtime_url(key)  # type: ignore[arg-type]

    @asynccontextmanager
    async def index_maintenance(self, home: Path) -> AsyncIterator[None]:
        key = getattr(home, "engine_start_dir", home)
        async with self._api_locks.setdefault(key, asyncio.Lock()):
            if (
                self._install_lock.locked()
                or self._platform_update
                or self._switch_maintenance
                or key in self._maintenance
            ):
                raise EngineBusyError("Runtime busy")
            self._maintenance.add(key)
            try:
                await self._stop_api(key, self._api_processes.get(key))
                yield
            finally:
                self._maintenance.discard(key)

    @staticmethod
    def workspace_environment(storage: RuntimeStorage) -> dict[str, str]:
        environment = {
            key: os.environ[key] for key in ALLOWED_ENGINE_ENV if key in os.environ
        }
        environment["BASIC_MEMORY_CONFIG_DIR"] = str(storage.basic_memory_dir)
        environment["BASIC_MEMORY_HOME"] = str(storage.placeholder_dir)
        environment["PYTHONUTF8"] = "1"
        return environment

    def workspace_database_settings(self, workspace_id: str) -> dict[str, str]:
        return config_store.workspace_database_settings(workspace_id)

    async def provision_workspace_database(self, workspace_id: str) -> dict[str, str]:
        return await config_store.provision_workspace_database(workspace_id)

    async def install_candidate_locked(
        self, data_root: Path, *, version: str, progress: Progress
    ) -> CandidateEnvironment:
        if not self._install_lock.locked():
            raise InstallError("install_busy")
        return await install_candidate(data_root, version, progress)

    @asynccontextmanager
    async def candidate_reservation(self) -> AsyncIterator[None]:
        if not self.claim_install():
            raise InstallError("install_busy")
        try:
            async with self._install_lock:
                if self._maintenance or self._index_users or self._platform_update:
                    raise InstallError("index_busy")
                yield
        finally:
            self.release_install()

    @asynccontextmanager
    async def install_execution(self) -> AsyncIterator[None]:
        async with self._install_lock:
            if (
                self._maintenance
                or self._index_users
                or self._platform_update
                or self._switch_maintenance
            ):
                raise InstallError("install_busy")
            yield

    @asynccontextmanager
    async def _install_guard_for_operator(self) -> AsyncIterator[None]:
        if self._switch_operator.get() and self._install_lock.locked():
            yield
            return
        async with self._install_lock:
            yield

    @staticmethod
    def _installing() -> dict[str, object]:
        return {
            "running": False,
            "installing": True,
            "reason": "Installation in progress",
        }

    async def ensure_api_server(
        self, storage: RuntimeStorage, data_root: Path
    ) -> dict[str, object]:
        operator = self._switch_operator.get()
        if self._platform_update:
            return {"running": False, "reason": "Platform update in progress"}
        if self._switch_maintenance and not operator:
            return {"running": False, "reason": "Engine switch maintenance"}
        key = storage.engine_start_dir
        if key in self._maintenance:
            return {"running": False, "reason": "Index maintenance"}
        if self._install_lock.locked() and not operator:
            running = self.running_runtime_url(storage)
            if running is None:
                return self._installing()
            return {"running": True, "url": running}
        async with self._api_locks.setdefault(key, asyncio.Lock()):
            return await self._ensure_api_server(storage, data_root)

    async def _ensure_api_server(
        self, storage: RuntimeStorage, data_root: Path
    ) -> dict[str, object]:
        operator = self._switch_operator.get()
        key = storage.engine_start_dir
        if self._platform_update:
            return {"running": False, "reason": "Platform update in progress"}
        if self._switch_maintenance and not operator:
            return {"running": False, "reason": "Engine switch maintenance"}
        if key in self._stop_pending:
            return {"running": False, "reason": "Engine stop unconfirmed"}
        process = self._api_processes.get(key)
        if process is None or process.returncode is not None or key not in self._ports:
            if self._install_lock.locked() and not operator:
                return self._installing()
            async with self._install_guard_for_operator():
                if self._platform_update:
                    return {"running": False, "reason": "Platform update in progress"}
                if self._switch_maintenance and not self._switch_operator.get():
                    return {"running": False, "reason": "Engine switch maintenance"}
                try:
                    python = self.runtime_python(data_root)
                except RuntimeSelectionInvalid:
                    return {"running": False, "reason": "Runtime selection invalid"}
                if not python.exists():
                    return {"running": False, "reason": "Basic Memory is not installed"}
                publisher = self._publisher
                if publisher is not None and not await publisher(storage):
                    return {
                        "running": False,
                        "reason": "Project registry could not be published",
                    }
                await asyncio.to_thread(prepare_engine_paths, storage)
                with storage.log_file.open("ab") as log:
                    process = await asyncio.create_subprocess_exec(
                        str(python),
                        str(Path(__file__).with_name("runtime_server.py")),
                        str(storage.users_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=log,
                        env=self.workspace_environment(storage),
                        cwd=str(storage.runtime_dir),
                        creationflags=(
                            subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                        ),
                        start_new_session=os.name != "nt",
                    )
                self._api_processes[key] = process
            assert process.stdout
            try:
                self._ports[key] = int(
                    await asyncio.wait_for(process.stdout.readline(), timeout=15)
                )
            except (ValueError, TimeoutError, asyncio.CancelledError) as error:
                await self._stop_api(key, process)
                if isinstance(error, asyncio.CancelledError):
                    raise
                return {"running": False, "reason": "Runtime failed to bind"}
        url = f"http://127.0.0.1:{self._ports[key]}"
        async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
            for attempt in range(60):
                if process.returncode is not None:
                    break
                if attempt:
                    await asyncio.sleep(0.5)
                try:
                    response = await client.get(dialect.health_openapi_url(url))
                except httpx.HTTPError:
                    continue
                if (
                    process.returncode is None
                    and response.status_code == 200
                    and dialect.is_healthy_openapi_payload(response.json())
                ):
                    return {"running": True, "url": url}
        await self._stop_api(key, process)
        return {
            "running": False,
            "reason": "Basic Memory API did not start; inspect its workspace log",
        }

    async def restart_workspace(self, storage: RuntimeStorage, data_root: Path) -> bool:
        if (
            self._install_lock.locked()
            or self._platform_update
            or self._switch_maintenance
        ):
            return False
        key = storage.engine_start_dir
        if key in self._maintenance or key in self._index_users:
            return False
        async with self._api_locks.setdefault(key, asyncio.Lock()):
            await self._stop_api(key, self._api_processes.get(key))
            runtime = await self._ensure_api_server(storage, data_root)
            return bool(runtime.get("running"))

    async def _stop_api(
        self, key: Path, process: asyncio.subprocess.Process | None
    ) -> None:
        pending = self._stop_pending.get(key)
        if pending is not None and (
            pending is not process or pending.returncode is not None
        ):
            # A dead launcher cannot prove that a previously failed tree stop succeeded.
            raise _StopUnconfirmed()
        if process is None:
            return
        self._stop_pending[key] = process
        await self.terminate_process(process)
        if process.returncode is None:
            raise _StopUnconfirmed()
        if self._stop_pending.get(key) is process:
            self._stop_pending.pop(key)
        if self._api_processes.get(key) is not process:
            raise _StopUnconfirmed()
        self._api_processes.pop(key)
        self._ports.pop(key, None)

    async def stop_workspace_apis(self) -> None:
        entries = tuple(self._api_processes.items())
        results = await asyncio.gather(
            *(self._stop_api(key, process) for key, process in entries),
            return_exceptions=True,
        )
        failed = False
        for result in results:
            if isinstance(result, BaseException):
                failed = True
                logger.warning("Engine stop unconfirmed (%s)", type(result).__name__)
        if failed or self._api_processes:
            raise _StopUnconfirmed()


_DEFAULT_RUNTIME: BasicMemoryRuntime | None = None


def default_runtime(data_root: Path | None = None) -> BasicMemoryRuntime:
    """Return the runtime bound to the process root, or an isolated runtime.

    The process-wide default runtime keeps the first bound deployment root and
    is never silently rebound to a different root. Callers building an engine
    for another explicit root receive a separate runtime instance; callers that
    intentionally share one runtime use ``bind_runtime``.
    """
    global _DEFAULT_RUNTIME
    requested = Path(data_root) if data_root is not None else None
    if _DEFAULT_RUNTIME is None:
        _DEFAULT_RUNTIME = BasicMemoryRuntime(requested)
        return _DEFAULT_RUNTIME
    if _DEFAULT_RUNTIME._data_root is None and requested is not None:
        _DEFAULT_RUNTIME._data_root = requested
        return _DEFAULT_RUNTIME
    if requested is None or _DEFAULT_RUNTIME._data_root == requested:
        return _DEFAULT_RUNTIME
    return BasicMemoryRuntime(requested)


def bind_runtime(runtime: BasicMemoryRuntime) -> BasicMemoryRuntime:
    """Explicitly bind the process-wide runtime shared with ``manager``."""
    global _DEFAULT_RUNTIME
    _DEFAULT_RUNTIME = runtime
    return runtime
