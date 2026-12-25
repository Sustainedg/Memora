"""Isolated engine process, fixture provider and sandbox rewrite helpers.

Everything in this module is used only for temporary compatibility preflight.
It never touches the active engine environment, a user's project directory or
a production Basic Memory database.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Mapping
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from memora.infrastructure.project_storage import (
    PreflightSandbox,
    SharedEngineStorage,
    UserStorage,
    directory_manifest,
    prepare_engine_paths,
)

_SERVER = Path(__file__).resolve().parents[2] / "runtime_server.py"
_ALLOWED_BASE_ENV = {
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "LANG",
    "LC_ALL",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}


class PreflightIsolationError(RuntimeError):
    """The sandbox cannot prove that candidate work is fully isolated."""


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def sandbox_environment(
    storage: UserStorage | SharedEngineStorage,
    sandbox: PreflightSandbox,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal environment that cannot inherit personal credentials."""
    environment = {
        key: os.environ[key] for key in _ALLOWED_BASE_ENV if key in os.environ
    }
    environment.update(
        {
            "BASIC_MEMORY_CONFIG_DIR": str(storage.basic_memory_dir),
            "BASIC_MEMORY_HOME": str(storage.placeholder_dir),
            "FASTEMBED_CACHE_PATH": str(sandbox.cache_dir),
            "HOME": str(sandbox.home_dir),
            "USERPROFILE": str(sandbox.home_dir),
            "TMP": str(sandbox.temp_dir),
            "TEMP": str(sandbox.temp_dir),
            "TMPDIR": str(sandbox.temp_dir),
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            # The candidate interpreter lives outside the sandbox; never let it
            # drop bytecode caches into a real engine environment.
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if extra:
        environment.update(extra)
    for key in environment:
        if key in {"BASIC_MEMORY_CONFIG_DIR", "BASIC_MEMORY_HOME"}:
            continue
        if key.startswith(("BASIC_MEMORY_", "MEMORA_", "BMP_")):
            raise PreflightIsolationError(
                "Sandbox environment leaked a platform variable"
            )
        upper = key.upper()
        if upper in {"OPENAI_API_KEY", "OPENAI_BASE_URL"} or upper.endswith(
            (
                "_API_KEY",
                "_API_TOKEN",
                "_ACCESS_KEY",
                "_SECRET_KEY",
                "_SECRET",
                "_TOKEN",
                "_PASSWORD",
            )
        ):
            raise PreflightIsolationError("Sandbox environment leaked a credential")
    return environment


class FixtureProvider:
    """Deterministic loopback OpenAI-compatible embedding/rerank fixture."""

    def __init__(self, *, default_dimensions: int = 384) -> None:
        self.default_dimensions = default_dimensions
        self.embedding_calls = 0
        self.rerank_calls = 0
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int | None = None

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("Fixture provider is not running")
        return f"http://127.0.0.1:{self.port}"

    def _record_embedding(self) -> None:
        with self._lock:
            self.embedding_calls += 1

    def _record_rerank(self) -> None:
        with self._lock:
            self.rerank_calls += 1

    def start(self) -> FixtureProvider:
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _json(self, status: int, body: object) -> None:
                payload = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                self._json(200, {"status": "ok"})

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, json.JSONDecodeError):
                    self._json(400, {"error": "invalid request"})
                    return
                path = self.path.split("?", 1)[0].rstrip("/")
                if path.endswith("/embeddings"):
                    fixture._record_embedding()
                    model = str(body.get("model", "preflight-embed"))
                    dimensions = fixture.default_dimensions
                    tail = model.rsplit("-", 1)[-1]
                    if tail.isdigit() and 0 < int(tail) <= 4096:
                        dimensions = int(tail)
                    inputs = body.get("input", "")
                    count = len(inputs) if isinstance(inputs, list) else 1
                    data = [
                        {
                            "object": "embedding",
                            "index": index,
                            "embedding": [1.0] * dimensions,
                        }
                        for index in range(count)
                    ]
                    self._json(
                        200,
                        {
                            "object": "list",
                            "data": data,
                            "model": model,
                            "usage": {"prompt_tokens": 1, "total_tokens": 1},
                        },
                    )
                    return
                if path.endswith("/rerank"):
                    fixture._record_rerank()
                    documents = body.get("documents", [])
                    results = [
                        {
                            "index": index,
                            "relevance_score": round(1.0 / (index + 1), 6),
                        }
                        for index in range(len(documents))
                    ]
                    self._json(
                        200,
                        {
                            "id": "preflight-rerank",
                            "results": results,
                            "meta": {"billed_units": {"search_units": 1}},
                        },
                    )
                    return
                self._json(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="memora-preflight-provider",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self.port = None


async def terminate_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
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


class IsolatedEngine:
    """One Basic Memory HTTP process with its own config, DB, cwd and loopback port."""

    def __init__(
        self,
        *,
        python: Path,
        storage: UserStorage | SharedEngineStorage,
        sandbox: PreflightSandbox,
        log_name: str,
    ) -> None:
        self.python = python
        self.storage = storage
        self.sandbox = sandbox
        self.log_name = log_name
        self.process: asyncio.subprocess.Process | None = None
        self.port: int | None = None
        self.url: str | None = None

    async def start(self, *, wait_seconds: float = 60.0) -> str:
        if self.process is not None and self.process.returncode is None:
            assert self.url is not None
            return self.url
        if not self.python.is_file():
            raise RuntimeError("Candidate interpreter is missing")
        await asyncio.to_thread(prepare_engine_paths, self.storage)
        environment = sandbox_environment(self.storage, self.sandbox)
        log_path = self.sandbox.log_dir / self.log_name
        with log_path.open("ab") as log:
            process = await asyncio.create_subprocess_exec(
                str(self.python),
                str(_SERVER),
                stdout=asyncio.subprocess.PIPE,
                stderr=log,
                env=environment,
                cwd=str(self.sandbox.root),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        self.process = process
        assert process.stdout is not None
        try:
            self.port = int(
                await asyncio.wait_for(process.stdout.readline(), timeout=30)
            )
        except (ValueError, TimeoutError, asyncio.CancelledError) as error:
            await terminate_process(process)
            self.process = None
            if isinstance(error, asyncio.CancelledError):
                raise
            raise RuntimeError("Candidate engine failed to bind") from error
        self.url = f"http://127.0.0.1:{self.port}"
        deadline = asyncio.get_running_loop().time() + wait_seconds
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                if process.returncode is not None:
                    await terminate_process(process)
                    self._forget()
                    raise RuntimeError("Candidate engine exited during startup")
                try:
                    response = await client.get(f"{self.url}/v2/projects/")
                except httpx.HTTPError:
                    await asyncio.sleep(0.5)
                    continue
                if response.status_code == 200:
                    return self.url
                await asyncio.sleep(0.5)
        await terminate_process(process)
        self._forget()
        raise RuntimeError("Candidate engine did not become ready")

    def _forget(self) -> None:
        """Drop every trace of a process that is no longer usable."""
        self.process = None
        self.port = None
        self.url = None

    async def stop(self) -> None:
        process = self.process
        self.process = None
        self.port = None
        self.url = None
        if process is not None:
            await terminate_process(process)


def copy_sandbox_tree(source: Path, target: Path) -> None:
    """Copy a stopped sandbox without following or preserving links."""
    source = source.resolve()
    target = target.resolve()
    if source == target or source in target.parents or target in source.parents:
        raise PreflightIsolationError("Source and candidate sandboxes overlap")
    if _is_link(source) or not source.is_dir():
        raise PreflightIsolationError("Source sandbox is invalid")
    if target.exists():
        if _is_link(target) or not target.is_dir() or any(target.iterdir()):
            raise PreflightIsolationError("Candidate sandbox already exists")
    else:
        target.mkdir(parents=True, mode=0o700)
    for current, names, files in os.walk(source, followlinks=False):
        directory = Path(current)
        relative = directory.relative_to(source)
        destination = target / relative
        destination.mkdir(parents=True, exist_ok=True)
        for name in names:
            path = directory / name
            if _is_link(path) or not path.is_dir():
                raise PreflightIsolationError(
                    "Sandbox contains an unsafe directory entry"
                )
        for name in files:
            path = directory / name
            if _is_link(path) or not path.is_file():
                raise PreflightIsolationError("Sandbox contains an unsafe file entry")
            shutil.copy2(path, destination / name)
    if directory_manifest(source) is None:  # pragma: no cover - defensive
        raise PreflightIsolationError("Source sandbox manifest unavailable")


def _rewrite_text_file(path: Path, replacements: list[tuple[str, str]]) -> bool:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise PreflightIsolationError("Sandbox file could not be read") from error
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    changed = text
    for old, new in replacements:
        changed = changed.replace(old, new)
    if changed == text:
        return False
    temporary = path.with_name(f"{path.name}.rewrite.tmp")
    try:
        temporary.write_text(changed, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _rewrite_sqlite(database: Path, replacements: list[tuple[str, str]]) -> None:
    if not database.is_file() or _is_link(database):
        return
    try:
        with closing(sqlite3.connect(database)) as connection:
            tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            ]
            for table in tables:
                quoted_table = '"' + str(table).replace('"', '""') + '"'
                try:
                    columns = [
                        row[1]
                        for row in connection.execute(
                            f"PRAGMA table_info({quoted_table})"
                        )
                    ]
                except sqlite3.OperationalError:
                    # A virtual table (for example sqlite-vec's ``vec0``) can only
                    # be introspected once its extension is loaded, which this
                    # helper deliberately does not do. Such tables hold vectors,
                    # not text references, and the byte scan in
                    # ``assert_no_references`` still guards the whole copy.
                    continue
                for column in columns:
                    quoted_column = '"' + str(column).replace('"', '""') + '"'
                    for old, new in replacements:
                        connection.execute(
                            f"UPDATE {quoted_table} SET {quoted_column} = "
                            f"replace({quoted_column}, ?, ?) "
                            f"WHERE typeof({quoted_column})='text' "
                            f"AND instr({quoted_column}, ?) > 0",
                            (old, new, old),
                        )
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("VACUUM")
    except sqlite3.Error as error:
        raise PreflightIsolationError("Sandbox database rewrite failed") from error


def rewrite_sandbox_references(
    root: Path,
    replacements: Mapping[str, str],
    sqlite_paths: list[Path],
) -> None:
    """Rewrite every copied config/text/DB reference to the old sandbox."""
    pairs = [(old, new) for old, new in replacements.items() if old and old != new]
    if not pairs:
        return
    sqlite_set = {path.resolve() for path in sqlite_paths}
    for database in sqlite_set:
        _rewrite_sqlite(database, pairs)
    for current, names, files in os.walk(root, followlinks=False):
        directory = Path(current)
        for name in names:
            path = directory / name
            if _is_link(path):
                raise PreflightIsolationError("Sandbox contains a link")
        for name in files:
            path = directory / name
            if _is_link(path) or not path.is_file():
                raise PreflightIsolationError("Sandbox contains an unsafe file")
            if path.resolve() in sqlite_set:
                continue
            _rewrite_text_file(path, pairs)


def assert_no_references(root: Path, forbidden: list[str]) -> None:
    """Refuse to launch when any copied file still names an old location or port."""
    needles = [item.encode("utf-8") for item in forbidden if item]
    if not needles:
        return
    for current, names, files in os.walk(root, followlinks=False):
        directory = Path(current)
        for name in names:
            if _is_link(directory / name):
                raise PreflightIsolationError("Sandbox contains a link")
        for name in files:
            path = directory / name
            if _is_link(path) or not path.is_file():
                raise PreflightIsolationError("Sandbox contains an unsafe file")
            try:
                with path.open("rb") as handle:
                    overlap = b""
                    while chunk := handle.read(1024 * 1024):
                        data = overlap + chunk
                        if any(needle in data for needle in needles):
                            raise PreflightIsolationError(
                                "Sandbox still references an old location or port"
                            )
                        overlap = data[-1024:]
            except OSError as error:
                raise PreflightIsolationError(
                    "Sandbox file could not be verified"
                ) from error


def sandbox_manifest(root: Path) -> str:
    return directory_manifest(root)


def remove_sandbox(root: Path) -> None:
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
