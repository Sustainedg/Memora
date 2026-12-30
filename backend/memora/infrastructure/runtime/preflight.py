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
from collections.abc import Mapping, Sequence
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

_SERVER = (
    Path(__file__).resolve().parents[1]
    / "engines"
    / "basic_memory"
    / "runtime_server.py"
)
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


_CONFIG_PROJECT_MAPS = ("projects", "memora_isolated_projects")
_CONFIG_PATH_FIELDS = frozenset({"semantic_embedding_cache_dir"})
_CONFIG_URL_FIELDS = frozenset(
    {"database_url", "semantic_embedding_api_base", "reranker_api_base"}
)


def _looks_like_absolute_path(value: str) -> bool:
    if not value:
        return False
    if value[0] in ("/", "\\"):
        return True
    return len(value) >= 3 and value[1] == ":" and value[2] in ("/", "\\")


def _is_path_name_character(character: str) -> bool:
    return character.isalnum() or character in "_-~."


def _path_suffix(value: str, old: str) -> str | None:
    if not old:
        return None
    old_base = old.rstrip("/\\") or old
    if value in (old, old_base):
        return ""
    if not value.startswith(old_base):
        return None
    remainder = value[len(old_base) :]
    if old_base in ("/", "\\"):
        return remainder
    if remainder[:1] in ("/", "\\"):
        return remainder
    return None


def _join_path_reference(new: str, old: str, suffix: str) -> str:
    if not suffix:
        return new
    if suffix[0] in ("/", "\\"):
        return new.rstrip("/\\") + suffix
    separator = "\\" if "\\" in new or "\\" in old else "/"
    return new.rstrip("/\\") + separator + suffix


def _rewrite_path_value(value: str, pairs: list[tuple[str, str]]) -> str:
    """Replace one filesystem path by full reference or directory prefix."""
    selected: tuple[int, str, str, str] | None = None
    for old, new in pairs:
        suffix = _path_suffix(value, old)
        if suffix is None:
            continue
        key_length = len(old.rstrip("/\\") or old)
        if selected is None or key_length > selected[0]:
            selected = (key_length, old, new, suffix)
    if selected is None:
        return value
    _, old, new, suffix = selected
    return _join_path_reference(new, old, suffix)


def _reference_boundary(value: str, start: int, end: int, old: str) -> bool:
    before = value[start - 1] if start > 0 else ""
    after = value[end] if end < len(value) else ""
    if _looks_like_absolute_path(old):
        if before and _is_path_name_character(before):
            return False
        return not (after and _is_path_name_character(after))
    if "://" in old:
        if before and before.isalnum():
            return False
        return not (after and after not in "/?#")
    if ":" in old:
        if before and (before.isdigit() or before in ".-"):
            return False
        return not (after and after.isdigit())
    if before and (before.isalnum() or before in "_-."):
        return False
    return not (after and (after.isalnum() or after in "_-."))


def _rewrite_reference_text(text: str, pairs: list[tuple[str, str]]) -> str:
    """Apply overlapping replacements once, preferring the longest reference."""
    ordered = sorted(
        ((old, new) for old, new in pairs if old and old != new),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    if not ordered:
        return text
    output: list[str] = []
    index = 0
    while index < len(text):
        for old, new in ordered:
            if text.startswith(old, index):
                end = index + len(old)
                if _reference_boundary(text, index, end, old):
                    output.append(new)
                    index = end
                    break
        else:
            output.append(text[index])
            index += 1
    return "".join(output)


def _contains_reference(text: str, forbidden: Sequence[str]) -> bool:
    for needle in sorted((item for item in forbidden if item), key=len, reverse=True):
        start = text.find(needle)
        while start != -1:
            end = start + len(needle)
            if _reference_boundary(text, start, end, needle):
                return True
            start = text.find(needle, start + 1)
    return False


def assert_config_no_references(
    config: Mapping[str, object], forbidden: Sequence[str]
) -> None:
    """Check decoded managed configuration for stale old references."""
    needles = [item for item in forbidden if item]
    if not needles:
        return

    def visit(value: object) -> None:
        if isinstance(value, str):
            if _contains_reference(value, needles):
                raise PreflightIsolationError(
                    "Candidate config still references an old location or port"
                )
        elif isinstance(value, Mapping):
            for key, item in value.items():
                visit(key)
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(config)


def _rewrite_text_file(path: Path, replacements: list[tuple[str, str]]) -> bool:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise PreflightIsolationError("Sandbox file could not be read") from error
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    changed = _rewrite_reference_text(text, replacements)
    if changed == text:
        return False
    temporary = path.with_name(f"{path.name}.rewrite.tmp")
    try:
        temporary.write_bytes(changed.encode("utf-8"))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _sqlite_identifier(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _sqlite_ascii_lower(value: str) -> str:
    return value.translate(
        str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    )


def _sqlite_table_flags(connection: sqlite3.Connection) -> dict[str, bool]:
    flags: dict[str, bool] = {}
    try:
        table_list = connection.execute("PRAGMA table_list").fetchall()
    except sqlite3.OperationalError:
        return flags
    for row in table_list:
        if len(row) >= 5 and str(row[0]) == "main":
            flags[str(row[1])] = bool(row[4])
    return flags


def _sqlite_without_rowid(
    connection: sqlite3.Connection,
    table: str,
    schema: str | None,
    table_flags: Mapping[str, bool] | None = None,
) -> bool:
    flags = table_flags if table_flags is not None else _sqlite_table_flags(connection)
    if table in flags:
        return flags[table]
    # Older SQLite builds may not expose PRAGMA table_list. Parse only the
    # table-option suffix after the closing parenthesis.
    if not schema:
        return False
    tail = schema.rsplit(")", 1)[-1] if ")" in schema else schema
    tokens = tail.replace(",", " ").upper().split()
    return any(
        first == "WITHOUT" and second == "ROWID"
        for first, second in zip(tokens, tokens[1:], strict=False)
    )


def _sqlite_table_key(
    column_rows: list[tuple[object, ...]],
    without_rowid: bool,
) -> tuple[list[str], bool]:
    """Choose a row key that addresses exactly one row, or refuse the table."""
    declared = {
        _sqlite_ascii_lower(str(row[1]))
        for row in column_rows
        if len(row) > 1 and row[1]
    }
    primary_key = [
        name
        for _, name in sorted(
            (
                (int(row[5]), str(row[1]))
                for row in column_rows
                if len(row) > 5 and row[5] and len(row) > 1 and row[1]
            ),
            key=lambda item: item[0],
        )
    ]
    if not without_rowid:
        for alias in ("rowid", "_rowid_", "oid"):
            if alias not in declared:
                # The alias is not shadowed by a declared business column.
                return [alias], True
    if not primary_key:
        raise PreflightIsolationError("Sandbox database table has no reliable row key")
    return primary_key, False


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
            table_flags = _sqlite_table_flags(connection)
            for table in tables:
                quoted_table = _sqlite_identifier(table)
                try:
                    column_rows = connection.execute(
                        f"PRAGMA table_info({quoted_table})"
                    ).fetchall()
                except sqlite3.OperationalError:
                    # A virtual table (for example sqlite-vec's ``vec0``) can only
                    # be introspected once its extension is loaded, which this
                    # helper deliberately does not do. Such tables hold vectors,
                    # not text references, and the byte scan in
                    # ``assert_no_references`` still guards the whole copy.
                    continue
                columns = [
                    str(row[1]) for row in column_rows if len(row) > 1 and row[1]
                ]
                if not columns:
                    continue
                schema_row = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (str(table),),
                ).fetchone()
                schema = (
                    str(schema_row[0])
                    if schema_row is not None and isinstance(schema_row[0], str)
                    else None
                )
                without_rowid = _sqlite_without_rowid(
                    connection, str(table), schema, table_flags
                )
                key_columns, uses_rowid = _sqlite_table_key(column_rows, without_rowid)
                key_select = (
                    [key_columns[0]]
                    if uses_rowid
                    else [_sqlite_identifier(column) for column in key_columns]
                )
                quoted_columns = [_sqlite_identifier(column) for column in columns]
                select_columns = ", ".join(quoted_columns)
                key_prefix = ", ".join(key_select)
                rows = connection.execute(
                    f"SELECT {key_prefix}, {select_columns} FROM {quoted_table}"
                ).fetchall()
                key_count = len(key_select)
                where_clause = " AND ".join(f"{key} = ?" for key in key_select)
                seen_keys: set[tuple[object, ...]] = set()
                for row in rows:
                    key_values = tuple(row[:key_count])
                    if not uses_rowid and any(value is None for value in key_values):
                        raise PreflightIsolationError(
                            "Sandbox database table has nullable row key"
                        )
                    if key_values in seen_keys:
                        raise PreflightIsolationError(
                            "Sandbox database table has duplicate row key"
                        )
                    seen_keys.add(key_values)
                for row in rows:
                    key_values = tuple(row[:key_count])
                    values = list(row[key_count:])
                    assignments: list[str] = []
                    parameters: list[object] = []
                    for index, value in enumerate(values):
                        if not isinstance(value, str):
                            continue
                        updated = _rewrite_reference_text(value, replacements)
                        if updated == value:
                            continue
                        assignments.append(f"{quoted_columns[index]} = ?")
                        parameters.append(updated)
                    if not assignments:
                        continue
                    cursor = connection.execute(
                        f"UPDATE {quoted_table} SET {', '.join(assignments)} "
                        f"WHERE {where_clause}",
                        (*parameters, *key_values),
                    )
                    if cursor.rowcount != 1:
                        raise PreflightIsolationError(
                            "Sandbox database row update did not match exactly one row"
                        )
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("VACUUM")
    except sqlite3.Error as error:
        raise PreflightIsolationError("Sandbox database rewrite failed") from error


def _is_managed_config_file(root: Path, path: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    parts = relative.parts
    if not parts or parts[-1] != "config.json":
        return False
    if parts == ("config", "config.json"):
        return True
    if parts == ("shared-engine", "config", "config.json"):
        return True
    return (
        len(parts) == 5
        and parts[0] == "users"
        and parts[2] == "config"
        and parts[3] == "basic-memory"
    )


def _discover_managed_config_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for current, names, files in os.walk(root, followlinks=False):
        directory = Path(current)
        for name in names:
            if _is_link(directory / name):
                raise PreflightIsolationError("Sandbox contains a link")
        if "config.json" not in files:
            continue
        path = directory / "config.json"
        if _is_link(path) or not path.is_file():
            raise PreflightIsolationError("Sandbox contains an unsafe file")
        if _is_managed_config_file(root, path):
            found.append(path)
    return found


def _rewrite_managed_config(path: Path, pairs: list[tuple[str, str]]) -> bool:
    """Rewrite structured engine configuration on decoded field values."""
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise PreflightIsolationError(
            "Managed sandbox config could not be read"
        ) from error
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PreflightIsolationError(
            "Managed sandbox config is not valid UTF-8"
        ) from error
    try:
        config = json.loads(text)
    except json.JSONDecodeError as error:
        raise PreflightIsolationError(
            "Managed sandbox config is invalid JSON"
        ) from error
    if not isinstance(config, dict):
        raise PreflightIsolationError("Managed sandbox config root must be an object")
    path_pairs = [(old, new) for old, new in pairs if _looks_like_absolute_path(old)]
    reference_pairs = [
        (old, new) for old, new in pairs if not _looks_like_absolute_path(old)
    ]
    changed = False
    for key in _CONFIG_PROJECT_MAPS:
        if key not in config:
            continue
        entries = config[key]
        if not isinstance(entries, dict):
            raise PreflightIsolationError(
                "Managed sandbox config project map is invalid"
            )
        for name, entry in list(entries.items()):
            if isinstance(entry, str):
                rewritten = _rewrite_path_value(entry, path_pairs)
                if rewritten != entry:
                    entries[name] = rewritten
                    changed = True
                continue
            if not isinstance(entry, dict):
                raise PreflightIsolationError(
                    "Managed sandbox config project entry is invalid"
                )
            raw_path = entry.get("path")
            if not isinstance(raw_path, str):
                raise PreflightIsolationError(
                    "Managed sandbox config project entry is invalid"
                )
            rewritten = _rewrite_path_value(raw_path, path_pairs)
            if rewritten != raw_path:
                entry["path"] = rewritten
                changed = True
    for key in _CONFIG_PATH_FIELDS:
        if key not in config:
            continue
        value = config[key]
        if value is None:
            continue
        if not isinstance(value, str):
            raise PreflightIsolationError(
                "Managed sandbox config path field is invalid"
            )
        rewritten = _rewrite_path_value(value, path_pairs)
        if rewritten != value:
            config[key] = rewritten
            changed = True
    for key in _CONFIG_URL_FIELDS:
        if key not in config:
            continue
        value = config[key]
        if value is None:
            continue
        if not isinstance(value, str):
            raise PreflightIsolationError("Managed sandbox config URL field is invalid")
        rewritten = _rewrite_reference_text(value, reference_pairs)
        if rewritten != value:
            config[key] = rewritten
            changed = True
    if not changed:
        return False
    temporary = path.with_name(f"{path.name}.rewrite.tmp")
    try:
        temporary.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
    except (OSError, UnicodeError) as error:
        raise PreflightIsolationError(
            "Managed sandbox config rewrite failed"
        ) from error
    finally:
        temporary.unlink(missing_ok=True)
    return True


def rewrite_sandbox_references(
    root: Path,
    replacements: Mapping[str, str],
    sqlite_paths: list[Path],
    config_paths: Sequence[Path] | None = None,
) -> None:
    """Rewrite every copied config/text/DB reference to the old sandbox."""
    pairs = [(old, new) for old, new in replacements.items() if old and old != new]
    if not pairs:
        return
    root = root.resolve()
    sqlite_set = {path.resolve() for path in sqlite_paths}
    if config_paths is None:
        config_list = _discover_managed_config_files(root)
    else:
        config_list = []
        for raw_path in config_paths:
            path = Path(raw_path)
            if _is_link(path):
                raise PreflightIsolationError("Managed sandbox config is a link")
            resolved = path.resolve()
            if root not in resolved.parents:
                raise PreflightIsolationError(
                    "Managed sandbox config is outside the candidate sandbox"
                )
            if not resolved.exists():
                continue
            if not resolved.is_file():
                raise PreflightIsolationError(
                    "Managed sandbox config is not a regular file"
                )
            config_list.append(resolved)
    config_set = set(config_list)
    for database in sqlite_set:
        _rewrite_sqlite(database, pairs)
    for config_path in config_list:
        _rewrite_managed_config(config_path, pairs)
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
            resolved = path.resolve()
            if resolved in sqlite_set or resolved in config_set:
                continue
            _rewrite_text_file(path, pairs)


def _bytes_contain_any(raw: bytes, needles: Sequence[bytes]) -> bool:
    return any(needle in raw for needle in needles if needle)


def _sqlite_contains_reference(
    database: Path,
    forbidden: Sequence[str],
    raw: bytes,
    needles: Sequence[bytes],
) -> bool:
    try:
        with closing(sqlite3.connect(database)) as connection:
            schema_rows = connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            for _, schema in schema_rows:
                if isinstance(schema, str) and _contains_reference(schema, forbidden):
                    return True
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
                    column_rows = connection.execute(
                        f"PRAGMA table_info({quoted_table})"
                    ).fetchall()
                except sqlite3.OperationalError:
                    continue
                columns = [row[1] for row in column_rows]
                if not columns:
                    continue
                select_columns = ", ".join(
                    '"' + str(column).replace('"', '""') + '"' for column in columns
                )
                try:
                    rows = connection.execute(
                        f"SELECT {select_columns} FROM {quoted_table}"
                    ).fetchall()
                except sqlite3.OperationalError:
                    return _bytes_contain_any(raw, needles)
                for row in rows:
                    for value in row:
                        if isinstance(value, str) and _contains_reference(
                            value, forbidden
                        ):
                            return True
                        if isinstance(value, bytes) and _bytes_contain_any(
                            value, needles
                        ):
                            return True
            return False
    except sqlite3.Error as error:
        raise PreflightIsolationError("Sandbox file could not be verified") from error


def _file_contains_reference(path: Path, forbidden: Sequence[str]) -> bool:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise PreflightIsolationError("Sandbox file could not be verified") from error
    needles = [item.encode("utf-8") for item in forbidden if item]
    if not needles:
        return False
    if raw.startswith(b"SQLite format 3\x00"):
        return _sqlite_contains_reference(path, forbidden, raw, needles)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _bytes_contain_any(raw, needles)
    return _contains_reference(text, forbidden)


def assert_no_references(
    root: Path,
    forbidden: list[str],
    *,
    exclude: set[Path] | None = None,
) -> None:
    """Refuse to launch when any copied file still names an old location or port."""
    needles = [item for item in forbidden if item]
    if not needles:
        return
    excluded = {path.resolve() for path in exclude} if exclude else set()
    for current, names, files in os.walk(root, followlinks=False):
        directory = Path(current)
        for name in names:
            if _is_link(directory / name):
                raise PreflightIsolationError("Sandbox contains a link")
        for name in files:
            path = directory / name
            if _is_link(path) or not path.is_file():
                raise PreflightIsolationError("Sandbox contains an unsafe file")
            if excluded and path.resolve() in excluded:
                continue
            if _file_contains_reference(path, needles):
                raise PreflightIsolationError(
                    "Sandbox still references an old location or port"
                )


def sandbox_manifest(root: Path) -> str:
    return directory_manifest(root)


def remove_sandbox(root: Path) -> None:
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
