"""Candidate Basic Memory environments and isolated compatibility preflight."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.engine import make_url

from memora import __version__, manager
from memora.domain.projects import (
    agent_project_name,
    validate_directory_name,
)
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.deployment import load_config
from memora.infrastructure.project_storage import (
    PreflightSandbox,
    RuntimeEnvironments,
    SharedEngineStorage,
    StoragePathViolation,
    UserStorage,
    create_project_directory,
    ensure_shared_layout,
    ensure_user_layout,
    prepare_engine_paths,
)
from memora.infrastructure.runtime.environments import (
    RuntimeSelectionInvalid,
    active_environment,
    environment_version,
    remove_environment,
)
from memora.infrastructure.runtime.packages import (
    CandidateEnvironment,
)
from memora.infrastructure.runtime.preflight import (
    FixtureProvider,
    IsolatedEngine,
    PreflightIsolationError,
    assert_config_no_references,
    assert_no_references,
    copy_sandbox_tree,
    remove_sandbox,
    rewrite_sandbox_references,
    sandbox_environment,
    sandbox_manifest,
)

logger = logging.getLogger(__name__)

_MAX_RECORDS = 50
_MAX_CAPABILITIES = 32
# Records are read back from a deployment file, so every text field carries the
# same kind of bound the runtime pointer uses. Version and OS labels stay wide
# enough for local version segments and multi-word OS release strings.
_VERSION_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z.+!_-]{0,31}$"
_OS_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z ._()+-]{0,63}$"
_CAPABILITY_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
_WORKER = (
    Path(__file__).resolve().parents[1]
    / "infrastructure"
    / "engines"
    / "basic_memory"
    / "worker.py"
)
_PREFLIGHT_FEATURE_MODEL = "preflight-embed-384"
_PREFLIGHT_RERANK_MODEL = "cohere/preflight-rerank"
_PREFLIGHT_RERANK_API_KEY = "preflight-synthetic-rerank-key"
_PREFLIGHT_EMBEDDING_API_KEY = "preflight-synthetic-embedding-key"


class CapabilityStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"
    UNVERIFIED = "unverified"


class CapabilityResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=_CAPABILITY_PATTERN)
    status: CapabilityStatus
    reason: str | None = Field(default=None, max_length=128)
    evidence: dict[str, object] = Field(default_factory=dict)


class FeatureProfile(BaseModel):
    """The synthetic feature configuration a preflight actually exercised."""

    model_config = ConfigDict(extra="forbid")

    embedding_provider: Literal["openai"] = "openai"
    embedding_model: str = _PREFLIGHT_FEATURE_MODEL
    embedding_dimensions: int = Field(default=384, ge=1, le=4096)
    reranker_enabled: bool = False
    reranker_provider: Literal["litellm"] | None = None
    reranker_model: str | None = None


class CompatibilityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    id: str = Field(default_factory=lambda: str(uuid4()))
    platform_version: str = Field(pattern=_VERSION_PATTERN)
    source_version: str | None = Field(default=None, pattern=_VERSION_PATTERN)
    target_version: str = Field(pattern=_VERSION_PATTERN)
    kind: Literal["first_install", "upgrade"]
    mode: Literal["isolated", "shared"]
    database: Literal["sqlite", "postgres"]
    os: str = Field(pattern=_OS_PATTERN)
    feature_config: dict[str, object]
    cross_version: bool
    verified: bool
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    capabilities: list[CapabilityResult] = Field(
        default_factory=list, max_length=_MAX_CAPABILITIES
    )
    evidence: dict[str, object] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def canonical_id(cls, value: str) -> str:
        try:
            return str(UUID(value))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("Invalid record id") from error


class CompatibilityFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    records: list[CompatibilityRecord] = Field(
        default_factory=list, max_length=_MAX_RECORDS
    )


class PreflightError(RuntimeError):
    """A preflight could not be completed; the message is a safe error code."""


class _CapabilityError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _safe_reason(error: BaseException) -> str:
    if isinstance(error, _CapabilityError):
        return error.code
    if isinstance(error, PreflightError):
        return str(error)
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, httpx.HTTPError):
        return "http_error"
    if isinstance(error, (OSError, StoragePathViolation)):
        return "storage"
    if isinstance(error, (ValueError, KeyError, TypeError)):
        return "invalid_data"
    return "internal"


class CompatibilityStore:
    """Durable deployment-level compatibility evidence, never containing paths."""

    def __init__(self, root: Path) -> None:
        self._layout = RuntimeEnvironments.for_root(root)
        self._path = self._layout.compatibility_file

    def _read(self) -> CompatibilityFile:
        path = self._path
        if not path.exists() and not path.is_symlink():
            return CompatibilityFile()
        if path.is_symlink() or not path.is_file():
            raise ValueError("Compatibility records are invalid")
        try:
            return CompatibilityFile.model_validate_json(path.read_bytes())
        except (OSError, ValueError, ValidationError) as error:
            raise ValueError("Compatibility records are invalid") from error

    def records(self) -> list[CompatibilityRecord]:
        return self._read().records

    def append(self, record: CompatibilityRecord) -> None:
        data = self._read()
        data.records.append(record)
        data.records = data.records[-_MAX_RECORDS:]
        path = self._path
        if path.exists() and (path.is_symlink() or not path.is_file()):
            raise ValueError("Compatibility records are invalid")
        temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(data.model_dump_json(indent=2), encoding="utf-8")
            if os.name != "nt":
                temporary.chmod(0o600)
            temporary.replace(path)
            if os.name != "nt":
                path.chmod(0o600)
        finally:
            temporary.unlink(missing_ok=True)

    def latest(self) -> CompatibilityRecord | None:
        records = self.records()
        return records[-1] if records else None

    def latest_for(
        self,
        *,
        platform_version: str,
        source_version: str | None,
        target_version: str,
        mode: str,
        database: str,
        operating_system: str,
        feature_config: dict[str, object],
    ) -> CompatibilityRecord | None:
        for record in reversed(self.records()):
            if (
                record.platform_version == platform_version
                and record.source_version == source_version
                and record.target_version == target_version
                and record.mode == mode
                and record.database == database
                and record.os == operating_system
                and record.feature_config == feature_config
            ):
                return record
        return None


@dataclass
class _SyntheticProject:
    platform_id: str
    owner_id: str
    directory_name: str
    engine_name: str
    token: str
    title: str
    root: Path
    note_rel: str = "周报/本周.md"
    attachment_rel: str = "附件/示例 附件.bin"
    empty_dir: str = "空目录"
    attachment_bytes: bytes = b""


@dataclass
class _EnginePlan:
    key: str
    storage: UserStorage | SharedEngineStorage
    projects: list[_SyntheticProject]
    main_root: Path
    database_url: str | None = None
    engine: IsolatedEngine | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    internal_ids: dict[str, int] = field(default_factory=dict)


@dataclass
class _SandboxPlan:
    root: Path
    sandbox: PreflightSandbox
    mode: Literal["isolated", "shared"]
    database: Literal["sqlite", "postgres"]
    engines: list[_EnginePlan]
    users: dict[str, UserStorage]
    owner_ids: dict[str, str]
    fixture: FixtureProvider
    python: Path | None = None
    old_ports: list[int] = field(default_factory=list)
    old_urls: list[str] = field(default_factory=list)
    source_manifest: str | None = None
    old_project_files: dict[str, dict[str, bytes]] = field(default_factory=dict)
    old_fixture_url: str | None = None
    old_fixture_port: int | None = None


def _default_os() -> str:
    return f"{platform.system()} {platform.release()} {platform.machine()}"


def _project_specs() -> list[tuple[str, str]]:
    """Two users share relative names; user A also has a space and Agent project."""
    return [
        ("user-a", "个人知识库"),
        ("user-a", "工作 资料"),
        ("user-a", agent_project_name("编程助手")),
        ("user-b", "个人知识库"),
        ("user-b", "工作 资料"),
    ]


def _build_plans(
    sandbox: PreflightSandbox,
    mode: Literal["isolated", "shared"],
    database: Literal["sqlite", "postgres"],
    database_urls: dict[str, str],
) -> tuple[list[_EnginePlan], dict[str, UserStorage], dict[str, str]]:
    owner_ids = {"user-a": str(uuid4()), "user-b": str(uuid4())}
    users = {label: sandbox.user(owner_id) for label, owner_id in owner_ids.items()}
    projects_by_owner: dict[str, list[_SyntheticProject]] = {
        label: [] for label in owner_ids
    }
    for index, (label, directory) in enumerate(_project_specs()):
        owner_id = owner_ids[label]
        storage = users[label]
        validate_directory_name(directory)
        token = f"preflighttoken{index}{uuid4().hex[:12]}"
        projects_by_owner[label].append(
            _SyntheticProject(
                platform_id=str(uuid4()),
                owner_id=owner_id,
                directory_name=directory,
                engine_name="",
                token=token,
                title=f"Preflight {label} {index}",
                root=storage.project_root(directory),
                attachment_bytes=(
                    b"\x00\xffpreflight-attachment-"
                    + token.encode("ascii")
                    + b"\xfe\x01"
                ),
            )
        )
    if mode == "shared":
        shared = sandbox.shared()
        projects: list[_SyntheticProject] = []
        for label in ("user-a", "user-b"):
            for project in projects_by_owner[label]:
                project.engine_name = f"p_{project.platform_id}"
                projects.append(project)
        return (
            [
                _EnginePlan(
                    key="shared",
                    storage=shared,
                    projects=projects,
                    main_root=shared.main_root,
                    database_url=database_urls.get("shared"),
                )
            ],
            users,
            owner_ids,
        )
    engines: list[_EnginePlan] = []
    for label in ("user-a", "user-b"):
        storage = users[label]
        projects = projects_by_owner[label]
        for index, project in enumerate(projects):
            project.engine_name = "main" if index == 0 else f"p_{project.platform_id}"
        engines.append(
            _EnginePlan(
                key=label,
                storage=storage,
                projects=projects,
                main_root=projects[0].root,
                database_url=database_urls.get(label),
            )
        )
    return engines, users, owner_ids


def _write_synthetic_file(root: Path, relative: str, payload: bytes) -> None:
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise PreflightIsolationError("Synthetic path is invalid")
    target = root.joinpath(*parts)
    resolved_root = root.resolve()
    if resolved_root not in target.resolve().parents:
        raise PreflightIsolationError("Synthetic path escapes its project")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)


def _note_content(project: _SyntheticProject) -> str:
    return (
        f"# {project.title}\n\n"
        f"中文合成内容，预检标记 {project.token}。\n"
        "这是一篇只用于隔离预检的笔记。\n"
    )


def _create_synthetic_files(plan: _SandboxPlan) -> None:
    for engine in plan.engines:
        for project in engine.projects:
            _write_synthetic_file(
                project.root,
                project.note_rel,
                _note_content(project).encode("utf-8"),
            )
            _write_synthetic_file(
                project.root, project.attachment_rel, project.attachment_bytes
            )
            (project.root / project.empty_dir).mkdir(parents=True, exist_ok=True)


def _settings(
    profile: FeatureProfile,
    fixture: FixtureProvider,
    sandbox: PreflightSandbox,
    database: Literal["sqlite", "postgres"],
    database_url: str | None,
) -> dict[str, object]:
    settings: dict[str, object] = {
        "database_backend": database,
        "semantic_embedding_provider": profile.embedding_provider,
        "semantic_embedding_model": profile.embedding_model,
        "semantic_embedding_dimensions": profile.embedding_dimensions,
        "semantic_embedding_api_base": f"{fixture.url}/v1",
        "semantic_embedding_api_key": _PREFLIGHT_EMBEDDING_API_KEY,
        "semantic_min_similarity": 0.0,
        "semantic_embedding_cache_dir": str(sandbox.cache_dir),
        "reranker_enabled": profile.reranker_enabled,
    }
    if profile.reranker_enabled:
        settings.update(
            {
                "reranker_provider": profile.reranker_provider or "litellm",
                "reranker_model": profile.reranker_model or _PREFLIGHT_RERANK_MODEL,
                "reranker_api_base": f"{fixture.url}/v1",
                "reranker_api_key": _PREFLIGHT_RERANK_API_KEY,
                "reranker_timeout": 20.0,
                "reranker_candidates": 5,
            }
        )
    if database == "postgres":
        if not database_url:
            raise PreflightIsolationError(
                "PostgreSQL preflight requires a disposable test database"
            )
        settings["database_url"] = database_url
    return settings


def _create_sandbox_layout(plan: _SandboxPlan) -> None:
    """Create sandbox directories and synthetic files off the event loop."""
    for storage in plan.users.values():
        ensure_user_layout(storage)
    if plan.mode == "shared":
        ensure_shared_layout(plan.sandbox.shared())
    for engine in plan.engines:
        for project in engine.projects:
            user_storage = plan.users[
                next(
                    label
                    for label, owner_id in plan.owner_ids.items()
                    if owner_id == project.owner_id
                )
            ]
            create_project_directory(user_storage, project.directory_name)
    _create_synthetic_files(plan)


async def _configure_sandbox(plan: _SandboxPlan, profile: FeatureProfile) -> None:
    await asyncio.to_thread(_create_sandbox_layout, plan)
    for engine in plan.engines:
        settings = _settings(
            profile,
            plan.fixture,
            plan.sandbox,
            plan.database,
            engine.database_url,
        )
        config: dict[str, object] = dict(settings)
        entries = {
            project.engine_name: {
                "path": str(project.root.resolve()),
                "mode": "local",
            }
            for project in engine.projects
        }
        if plan.mode == "shared":
            entries["main"] = {
                "path": str(engine.main_root.resolve()),
                "mode": "local",
            }
            config["default_project"] = "main"
        else:
            config["default_project"] = engine.projects[0].engine_name
        config["projects"] = entries
        await workspace_configs.initialize(
            engine.storage,
            engine.main_root,
            {key: str(value) for key, value in settings.items()},
        )
        await workspace_configs.update(engine.storage, config)
        await asyncio.to_thread(prepare_engine_paths, engine.storage)


def _engine_databases(plan: _SandboxPlan) -> list[Path]:
    if plan.database != "sqlite":
        return []
    return [
        engine.storage.database
        for engine in plan.engines
        if isinstance(engine.storage, (UserStorage, SharedEngineStorage))
    ]


async def _read_config(engine: _EnginePlan) -> dict[str, object]:
    return await workspace_configs.read(engine.storage)


def _expected_entries(plan: _SandboxPlan, engine: _EnginePlan) -> dict[str, Path]:
    entries = {
        project.engine_name: project.root.resolve() for project in engine.projects
    }
    if plan.mode == "shared":
        entries["main"] = engine.main_root.resolve()
    return entries


async def _verify_config(
    plan: _SandboxPlan,
    engine: _EnginePlan,
    profile: FeatureProfile | None = None,
) -> dict[str, object]:
    config = await _read_config(engine)
    await asyncio.to_thread(_verify_config_data, plan, engine, config, profile)
    return config


def _verify_config_data(
    plan: _SandboxPlan,
    engine: _EnginePlan,
    config: dict[str, object],
    profile: FeatureProfile | None = None,
) -> None:
    entries = config.get("projects")
    if not isinstance(entries, dict) or not entries:
        raise _CapabilityError("config_projects_invalid")
    expected = _expected_entries(plan, engine)
    root = plan.root.resolve()
    actual: dict[Path, str] = {}
    for key, raw in entries.items():
        value = raw.get("path") if isinstance(raw, dict) else raw
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise _CapabilityError("config_project_path_invalid")
        path = Path(value).resolve()
        # Basic Memory rewrites configured project keys to their permalink form,
        # so a published entry is identified by its path, never by its name.
        if path in actual:
            raise _CapabilityError("config_project_path_duplicate")
        actual[path] = str(key)
    if set(actual) != set(expected.values()):
        raise _CapabilityError("config_projects_mismatch")
    for path in actual:
        if root not in path.parents:
            raise _CapabilityError("config_project_path_outside_sandbox")
    default = config.get("default_project")
    if not isinstance(default, str) or default not in entries:
        raise _CapabilityError("config_default_invalid")
    raw_default = entries[default]
    raw_value = (
        raw_default.get("path") if isinstance(raw_default, dict) else raw_default
    )
    if not isinstance(raw_value, str):
        raise _CapabilityError("config_default_invalid")
    default_path = Path(raw_value).resolve()
    if plan.mode == "shared":
        if default_path != engine.main_root.resolve():
            raise _CapabilityError("config_default_invalid")
        main_root = engine.main_root.resolve()
        if any(main_root.iterdir()):
            raise _CapabilityError("shared_main_not_empty")
    elif default_path != engine.projects[0].root.resolve():
        raise _CapabilityError("config_default_invalid")
    if config.get("database_backend", "sqlite") != plan.database:
        raise _CapabilityError("config_database_mismatch")
    if plan.database == "sqlite":
        if config.get("database_url"):
            raise _CapabilityError("config_database_url_unexpected")
        database = engine.storage.database.resolve()
        if plan.root.resolve() not in database.parents:
            raise _CapabilityError("config_database_outside_sandbox")
    else:
        url = config.get("database_url")
        if not isinstance(url, str) or url != engine.database_url:
            raise _CapabilityError("config_database_url_mismatch")
    expected_api_base = f"{plan.fixture.url}/v1"
    if config.get("semantic_embedding_api_base") != expected_api_base:
        raise _CapabilityError("config_embedding_api_base_mismatch")
    if config.get("semantic_embedding_cache_dir") != str(plan.sandbox.cache_dir):
        raise _CapabilityError("config_cache_dir_mismatch")
    raw_reranker_enabled = config.get("reranker_enabled", False)
    if raw_reranker_enabled is None:
        reranker_enabled = False
    elif isinstance(raw_reranker_enabled, bool):
        reranker_enabled = raw_reranker_enabled
    else:
        raise _CapabilityError("config_reranker_invalid")
    if profile is not None and reranker_enabled != profile.reranker_enabled:
        raise _CapabilityError("config_reranker_mismatch")
    if reranker_enabled:
        provider = config.get("reranker_provider")
        model = config.get("reranker_model")
        api_key = config.get("reranker_api_key")
        timeout = config.get("reranker_timeout")
        candidates = config.get("reranker_candidates")
        if not isinstance(provider, str) or not provider:
            raise _CapabilityError("config_reranker_invalid")
        if not isinstance(model, str) or not model:
            raise _CapabilityError("config_reranker_invalid")
        if config.get("reranker_api_base") != expected_api_base:
            raise _CapabilityError("config_reranker_api_base_mismatch")
        if not isinstance(api_key, str) or not api_key:
            raise _CapabilityError("config_reranker_invalid")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise _CapabilityError("config_reranker_invalid")
        if (
            isinstance(candidates, bool)
            or not isinstance(candidates, int)
            or candidates <= 0
        ):
            raise _CapabilityError("config_reranker_invalid")
    else:
        reranker_base = config.get("reranker_api_base")
        if reranker_base is not None and reranker_base != expected_api_base:
            raise _CapabilityError("config_reranker_api_base_mismatch")


async def _start_engine(engine: _EnginePlan, python: Path, plan: _SandboxPlan) -> str:
    if engine.engine is None:
        engine.engine = IsolatedEngine(
            python=python,
            storage=engine.storage,
            sandbox=plan.sandbox,
            log_name=f"{engine.key}.log",
        )
    return await engine.engine.start()


async def _stop_engines(plan: _SandboxPlan) -> None:
    for engine in plan.engines:
        if engine.engine is not None:
            await engine.engine.stop()


async def _sync_registry(client: httpx.AsyncClient, url: str) -> None:
    response = await client.post(f"{url}/v2/projects/config/sync")
    if response.status_code != 200:
        raise _CapabilityError("registry_sync_failed")


async def _project_list(client: httpx.AsyncClient, url: str) -> list[dict[str, object]]:
    response = await client.get(f"{url}/v2/projects/")
    if response.status_code != 200:
        raise _CapabilityError("project_list_failed")
    payload = response.json()
    projects = payload.get("projects") if isinstance(payload, dict) else None
    if not isinstance(projects, list):
        raise _CapabilityError("project_list_invalid")
    return [item for item in projects if isinstance(item, dict)]


async def _register_and_verify(
    plan: _SandboxPlan, engine: _EnginePlan, url: str
) -> dict[str, object]:
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        await _sync_registry(client, url)
        rows = await _project_list(client, url)
    return await asyncio.to_thread(_register_rows, plan, engine, rows)


def _register_rows(
    plan: _SandboxPlan, engine: _EnginePlan, rows: list[dict[str, object]]
) -> dict[str, object]:
    expected = _expected_entries(plan, engine)
    by_path: dict[Path, dict[str, object]] = {}
    internal_ids: set[int] = set()
    external_ids: set[str] = set()
    for row in rows:
        raw_path = row.get("path")
        if not isinstance(raw_path, str) or not Path(raw_path).is_absolute():
            raise _CapabilityError("registration_path_invalid")
        path = Path(raw_path).resolve()
        if path in by_path:
            raise _CapabilityError("registration_path_duplicate")
        internal = row.get("id")
        external = row.get("external_id")
        if type(internal) is not int or internal <= 0:
            raise _CapabilityError("registration_internal_id_invalid")
        if not isinstance(external, str):
            raise _CapabilityError("registration_external_id_invalid")
        try:
            from uuid import UUID

            canonical_external = str(UUID(external))
        except ValueError as error:
            raise _CapabilityError("registration_external_id_invalid") from error
        if internal in internal_ids or canonical_external in external_ids:
            raise _CapabilityError("registration_id_duplicate")
        internal_ids.add(internal)
        external_ids.add(canonical_external)
        by_path[path] = row
    if set(by_path) != set(expected.values()):
        raise _CapabilityError("registration_paths_mismatch")
    engine.external_ids = {}
    engine.internal_ids = {}
    for project in engine.projects:
        row = by_path[project.root.resolve()]
        engine.external_ids[project.engine_name] = str(row["external_id"])
        engine.internal_ids[project.engine_name] = int(row["id"])
    if plan.mode == "shared":
        main = by_path.get(engine.main_root.resolve())
        if main is None:
            raise _CapabilityError("shared_main_missing")
    return {
        "projects": len(engine.projects),
        "dual_ids_unique": True,
        "main_empty": plan.mode != "shared" or not any(engine.main_root.iterdir()),
    }


async def _scoped_search(
    client: httpx.AsyncClient,
    url: str,
    engine: _EnginePlan,
    project_ids: list[int],
    query: str,
    mode: Literal["fts", "vector", "hybrid"],
) -> list[dict[str, object]]:
    response = await client.request(
        "QUERY",
        f"{url}/v2/search/",
        json={"text": query, "retrieval_mode": mode, "project_ids": project_ids},
    )
    if response.status_code != 200:
        raise _CapabilityError("search_failed")
    payload = response.json()
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise _CapabilityError("search_invalid")
    expected_external = {
        internal: external
        for name, internal in engine.internal_ids.items()
        for external in [engine.external_ids[name]]
    }
    for row in rows:
        if not isinstance(row, dict):
            raise _CapabilityError("search_invalid")
        internal = row.get("project_id")
        external = row.get("project_external_id")
        file_path = row.get("file_path")
        if (
            type(internal) is not int
            or internal not in project_ids
            or expected_external.get(internal) != external
            or not isinstance(file_path, str)
        ):
            raise _CapabilityError("search_identity_mismatch")
    return [row for row in rows if isinstance(row, dict)]


async def _wait_for_search(
    client: httpx.AsyncClient,
    url: str,
    engine: _EnginePlan,
    project: _SyntheticProject,
    token: str,
    *,
    mode: Literal["fts", "vector", "hybrid"] = "fts",
    wait_seconds: float,
    interval: float,
    expect_present: bool = True,
) -> list[dict[str, object]]:
    internal = engine.internal_ids[project.engine_name]
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while asyncio.get_running_loop().time() < deadline:
        rows = await _scoped_search(client, url, engine, [internal], token, mode)
        if expect_present and rows:
            return rows
        if not expect_present and not rows:
            return rows
        await asyncio.sleep(interval)
    raise _CapabilityError("search_timeout" if expect_present else "delete_timeout")


async def _read_note(
    client: httpx.AsyncClient,
    url: str,
    engine: _EnginePlan,
    project: _SyntheticProject,
    relative: str,
) -> str:
    external = engine.external_ids[project.engine_name]
    response = await client.request(
        "QUERY",
        f"{url}/v2/projects/{external}/knowledge/resolve",
        json={"identifier": relative, "strict": True},
    )
    if response.status_code != 200:
        raise _CapabilityError("note_resolve_failed")
    resolved = response.json()
    entity_id = resolved.get("external_id") if isinstance(resolved, dict) else None
    if not isinstance(entity_id, str):
        raise _CapabilityError("note_resolve_invalid")
    response = await client.get(
        f"{url}/v2/projects/{external}/knowledge/entities/{entity_id}"
    )
    if response.status_code != 200:
        raise _CapabilityError("note_read_failed")
    payload = response.json()
    content = payload.get("content") if isinstance(payload, dict) else None
    if not isinstance(content, str):
        raise _CapabilityError("note_read_invalid")
    return content


async def _check_registration(plan: _SandboxPlan) -> dict[str, object]:
    evidence: dict[str, object] = {}
    all_external: set[str] = set()
    for engine in plan.engines:
        url = await _start_engine(engine, _current_python(plan), plan)
        data = await _register_and_verify(plan, engine, url)
        for external in engine.external_ids.values():
            if external in all_external:
                raise _CapabilityError("registration_external_id_not_global")
            all_external.add(external)
        evidence[engine.key] = data
    return evidence


def _current_python(plan: _SandboxPlan) -> Path:
    python = plan.python
    if python is None:
        raise PreflightError("candidate_runtime_missing")
    return python


async def _check_config(
    plan: _SandboxPlan,
    profile: FeatureProfile | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for engine in plan.engines:
        await _verify_config(plan, engine, profile)
        result[engine.key] = {"projects": len(engine.projects), "valid": True}
    return result


async def _check_isolation(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    checked = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            url = engine.engine.url
            for project in engine.projects:
                rows = await _wait_for_search(
                    client,
                    url,
                    engine,
                    project,
                    project.token,
                    wait_seconds=wait_seconds,
                    interval=interval,
                )
                if not any(
                    row.get("project_id") == engine.internal_ids[project.engine_name]
                    for row in rows
                ):
                    raise _CapabilityError("search_project_identity_mismatch")
                checked += 1
            if plan.mode == "shared":
                internal_all = list(engine.internal_ids.values())
                for project in engine.projects:
                    rows = await _scoped_search(
                        client, url, engine, internal_all, project.token, "fts"
                    )
                    if any(
                        row.get("project_id")
                        != engine.internal_ids[project.engine_name]
                        for row in rows
                    ):
                        raise _CapabilityError("cross_project_result_leak")
    return {"searched_projects": checked}


async def _check_synthetic_write_read(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    written = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            url = engine.engine.url
            for project in engine.projects:
                token = f"writetoken{uuid4().hex[:12]}"
                relative = "预检/写入 测试.md"
                await asyncio.to_thread(
                    _write_synthetic_file,
                    project.root,
                    relative,
                    (f"# 写入测试\n\n{token}\n").encode(),
                )
                deadline = asyncio.get_running_loop().time() + wait_seconds
                content = ""
                while asyncio.get_running_loop().time() < deadline:
                    rows = await _scoped_search(
                        client,
                        url,
                        engine,
                        [engine.internal_ids[project.engine_name]],
                        token,
                        "fts",
                    )
                    if rows:
                        content = await _read_note(
                            client, url, engine, project, relative
                        )
                        if token in content:
                            break
                    await asyncio.sleep(interval)
                if token not in content:
                    raise _CapabilityError("synthetic_read_timeout")
                written += 1
    return {"projects": written}


async def _check_external_changes(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    operations = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            url = engine.engine.url
            for project in engine.projects:
                relative = "外部/新增 笔记.md"
                path = project.root.joinpath("外部", "新增 笔记.md")
                first = f"externaltoken{uuid4().hex[:12]}"
                second = f"externalchanged{uuid4().hex[:12]}"
                await asyncio.to_thread(
                    _write_synthetic_file,
                    project.root,
                    relative,
                    (f"# 外部新增\n\n{first}\n").encode(),
                )
                await _wait_for_search(
                    client,
                    url,
                    engine,
                    project,
                    first,
                    wait_seconds=wait_seconds,
                    interval=interval,
                )
                operations += 1
                await asyncio.to_thread(
                    path.write_text, f"# 外部修改\n\n{second}\n", encoding="utf-8"
                )
                deadline = asyncio.get_running_loop().time() + wait_seconds
                changed = False
                while asyncio.get_running_loop().time() < deadline:
                    rows = await _scoped_search(
                        client,
                        url,
                        engine,
                        [engine.internal_ids[project.engine_name]],
                        second,
                        "fts",
                    )
                    if rows:
                        changed = True
                        break
                    await asyncio.sleep(interval)
                if not changed:
                    raise _CapabilityError("external_modify_timeout")
                operations += 1
                await asyncio.to_thread(path.unlink)
                deadline = asyncio.get_running_loop().time() + wait_seconds
                removed = False
                while asyncio.get_running_loop().time() < deadline:
                    rows = await _scoped_search(
                        client,
                        url,
                        engine,
                        [engine.internal_ids[project.engine_name]],
                        second,
                        "fts",
                    )
                    if not rows:
                        removed = True
                        break
                    await asyncio.sleep(interval)
                if not removed:
                    raise _CapabilityError("external_delete_timeout")
                operations += 1
    return {"operations": operations}


async def _reindex_project(
    plan: _SandboxPlan,
    python: Path,
    engine: _EnginePlan,
    project: _SyntheticProject,
) -> None:
    environment = sandbox_environment(engine.storage, plan.sandbox)
    process = await asyncio.create_subprocess_exec(
        str(python),
        str(_WORKER),
        str(engine.storage.users_dir),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        env=environment,
        cwd=str(plan.sandbox.root),
    )
    payload = json.dumps(
        {"action": "index", "project": project.engine_name, "full": True}
    ).encode("utf-8")
    try:
        _, stderr = await asyncio.wait_for(process.communicate(payload), timeout=600)
    except TimeoutError as error:
        process.kill()
        await asyncio.wait_for(process.wait(), 5)
        raise _CapabilityError("reindex_timeout") from error
    finally:
        if process.returncode is None:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
    if process.returncode or len(stderr or b"") > 65536:
        raise _CapabilityError("reindex_failed")


async def _check_reindex(plan: _SandboxPlan, python: Path) -> dict[str, object]:
    rebuilt = 0
    await _stop_engines(plan)
    for engine in plan.engines:
        for project in engine.projects:
            await _reindex_project(plan, python, engine, project)
            rebuilt += 1
    await _check_registration(plan)
    return {"projects": rebuilt}


async def _check_vector_search(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    projects = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            url = engine.engine.url
            for project in engine.projects:
                await _wait_for_search(
                    client,
                    url,
                    engine,
                    project,
                    project.token,
                    mode="vector",
                    wait_seconds=wait_seconds,
                    interval=interval,
                )
                projects += 1
    return {"projects": projects}


async def _check_hybrid_search(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    projects = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            url = engine.engine.url
            for project in engine.projects:
                await _wait_for_search(
                    client,
                    url,
                    engine,
                    project,
                    project.token,
                    mode="hybrid",
                    wait_seconds=wait_seconds,
                    interval=interval,
                )
                projects += 1
    return {"projects": projects}


async def _check_rerank(plan: _SandboxPlan) -> dict[str, object]:
    assert plan.fixture is not None
    evidence: dict[str, object] = {}
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            before = plan.fixture.rerank_calls
            project = engine.projects[0]
            await _scoped_search(
                client,
                engine.engine.url,
                engine,
                [engine.internal_ids[project.engine_name]],
                project.token,
                "hybrid",
            )
            if plan.fixture.rerank_calls <= before:
                raise _CapabilityError("rerank_not_invoked")
            evidence["calls"] = plan.fixture.rerank_calls - before
    return evidence


def _frontmatter(text: str) -> tuple[str | None, str]:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[3:end].strip(), text[end + 4 :].lstrip("\n")
    return None, text


def _capture_project_files(plan: _SandboxPlan) -> dict[str, dict[str, bytes]]:
    captured: dict[str, dict[str, bytes]] = {}
    for engine in plan.engines:
        for project in engine.projects:
            files: dict[str, bytes] = {}
            for path in sorted(project.root.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    files[path.relative_to(project.root).as_posix()] = path.read_bytes()
            captured[f"{project.owner_id}:{project.directory_name}"] = files
    return captured


def _check_old_files(
    plan: _SandboxPlan,
    source: _SandboxPlan | None,
    old_files: dict[str, dict[str, bytes]],
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    """Compare old bytes with the candidate copy; the caller runs it in a thread."""
    attachment_count = 0
    metadata_changed = 0
    old_checked = 0
    for engine in plan.engines:
        for project in engine.projects:
            attachment = project.root.joinpath(*project.attachment_rel.split("/"))
            if (
                not attachment.is_file()
                or attachment.read_bytes() != project.attachment_bytes
            ):
                raise _CapabilityError("attachment_changed")
            attachment_count += 1
            key = f"{project.owner_id}:{project.directory_name}"
            baseline = old_files.get(key)
            if source is not None:
                if baseline is None:
                    raise _CapabilityError("source_files_missing")
                for relative, payload in baseline.items():
                    current = project.root.joinpath(*relative.split("/"))
                    if not current.is_file():
                        raise _CapabilityError("old_file_missing")
                    if relative == project.attachment_rel:
                        if current.read_bytes() != payload:
                            raise _CapabilityError("old_attachment_changed")
                    elif relative.endswith(".md"):
                        old_front, old_body = _frontmatter(
                            payload.decode("utf-8", errors="replace")
                        )
                        new_front, new_body = _frontmatter(
                            current.read_text("utf-8", errors="replace")
                        )
                        if old_front != new_front:
                            metadata_changed += 1
                        if project.token in old_body:
                            if project.token not in new_body:
                                raise _CapabilityError("old_note_content_changed")
                        elif old_body != new_body:
                            raise _CapabilityError("old_note_content_changed")
                    old_checked += 1
    old_result = (
        {"source_files": old_checked, "preserved": True}
        if source is not None
        else {"reason": "first install has no source files"}
    )
    metadata_result = {
        "changed_files": metadata_changed,
        "body_tokens_preserved": True,
    }
    return old_result, {"attachments": attachment_count}, metadata_result


async def _index_counts(plan: _SandboxPlan) -> dict[str, object]:
    from memora.infrastructure.notes.views import workspace_summary

    totals = {"notes": 0, "vectors_total": 0, "vectors_ready": 0, "unknown": False}
    for engine in plan.engines:
        for project in engine.projects:
            external = engine.external_ids.get(project.engine_name)
            if not external:
                continue
            summary = await workspace_summary(
                engine.storage,
                project.root,
                external,
                include_previews=False,
            )
            notes = summary.get("notes")
            if isinstance(notes, int):
                totals["notes"] += notes
            vectors = summary.get("vectors")
            if not isinstance(vectors, dict) or not vectors.get("available"):
                totals["unknown"] = True
                continue
            totals["vectors_total"] += int(vectors.get("total") or 0)
            totals["vectors_ready"] += int(vectors.get("ready") or 0)
    return totals


class _CapabilityRun:
    def __init__(self) -> None:
        self.results: list[CapabilityResult] = []

    def add(
        self,
        name: str,
        status: CapabilityStatus,
        reason: str | None = None,
        evidence: dict[str, object] | None = None,
    ) -> None:
        self.results.append(
            CapabilityResult(
                name=name,
                status=status,
                reason=reason,
                evidence=evidence or {},
            )
        )

    async def check(
        self,
        name: str,
        operation: Callable[[], Awaitable[dict[str, object]]],
    ) -> bool:
        try:
            evidence = await operation()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - capability boundary
            logger.warning("预检能力 %s 失败（%s）", name, type(error).__name__)
            self.add(name, CapabilityStatus.FAILED, _safe_reason(error))
            return False
        self.add(name, CapabilityStatus.PASSED, evidence=evidence)
        return True

    def not_applicable(self, name: str, reason: str) -> None:
        self.add(name, CapabilityStatus.NOT_APPLICABLE, reason)

    def unverified(self, name: str, reason: str) -> None:
        self.add(name, CapabilityStatus.UNVERIFIED, reason)


def _verified(results: list[CapabilityResult], *, cross_version: bool) -> bool:
    if not cross_version and any(
        result.name == "cross_version" and result.status == CapabilityStatus.UNVERIFIED
        for result in results
    ):
        return False
    for result in results:
        if result.status in {CapabilityStatus.FAILED, CapabilityStatus.UNVERIFIED}:
            return False
        if result.status == CapabilityStatus.NOT_APPLICABLE and not result.reason:
            return False
    return bool(results)


class EnginePreflightService:
    """Install candidates separately and prove compatibility in disposable sandboxes."""

    def __init__(
        self,
        root: Path,
        *,
        mode: Literal["isolated", "shared"] | None = None,
        database: Literal["sqlite", "postgres"] | None = None,
        platform_version: str | None = None,
        os_label: str | None = None,
        feature_profile: FeatureProfile | None = None,
        timeout: float = 45.0,
        interval: float = 0.5,
    ) -> None:
        self.root = Path(root).resolve()
        self._mode = mode
        self._database = database
        self._platform_version = platform_version or __version__
        self._os = os_label or _default_os()
        self._profile = feature_profile or FeatureProfile()
        self._timeout = timeout
        self._interval = interval
        self.store = CompatibilityStore(self.root)

    def _resolve_mode(self) -> Literal["isolated", "shared"]:
        if self._mode:
            return self._mode
        from memora.infrastructure.runtime.layout import shared_engine

        return "shared" if shared_engine() else "isolated"

    def _resolve_database(self) -> Literal["sqlite", "postgres"]:
        if self._database:
            return self._database
        try:
            config = load_config(self.root)
        except (RuntimeError, ValueError):
            config = None
        if config and make_url(config.database_url).drivername in {
            "postgresql",
            "postgresql+asyncpg",
        }:
            return "postgres"
        return "sqlite"

    def _postgres_admin_url(self) -> str | None:
        try:
            config = load_config(self.root)
        except (RuntimeError, ValueError):
            config = None
        if config and make_url(config.database_url).drivername in {
            "postgresql",
            "postgresql+asyncpg",
        }:
            return config.database_url
        return os.getenv("MEMORA_TEST_SETUP_POSTGRES_URL")

    async def preflight_version(
        self,
        version: str,
        *,
        upgrade: bool = False,
        progress: Callable[..., None] | None = None,
    ) -> CompatibilityRecord:
        def report(
            stage: str, package: str = "", completed: int = 0, total: int = 0
        ) -> None:
            if progress is not None:
                progress(stage, package, completed, total)

        # Installation and verification are one reservation: a preflight reads
        # the active interpreter and the live deployment, so an install, index
        # run, maintenance task or platform update must not slip in between.
        async with manager.candidate_reservation():
            candidate = await manager.install_candidate_locked(
                self.root, version=version, progress=report
            )
            return await self.run_preflight(
                candidate, upgrade=upgrade, progress=progress
            )

    async def run_preflight(
        self,
        candidate: CandidateEnvironment,
        *,
        upgrade: bool = False,
        progress: Callable[..., None] | None = None,
    ) -> CompatibilityRecord:
        """Verify one already installed candidate and discard it on failure."""
        del progress
        try:
            if upgrade:
                try:
                    source = await asyncio.to_thread(active_environment, self.root)
                except RuntimeSelectionInvalid as error:
                    raise PreflightError("source_runtime_invalid") from error
                if not await asyncio.to_thread(source.python.is_file):
                    raise PreflightError("source_runtime_missing")
                source_version = await asyncio.to_thread(
                    environment_version, source.root
                )
                if not source_version:
                    raise PreflightError("source_runtime_missing")
                record = await self.preflight_candidate(
                    candidate,
                    source_python=source.python,
                    source_version=source_version,
                )
            else:
                record = await self.preflight_candidate(candidate)
        except BaseException:
            # A candidate that failed verification is never activated, so it
            # is removed instead of being left behind as unreachable disk use.
            # Cleanup must never hide the failure that triggered it.
            await self._discard_candidate(candidate)
            raise
        if not record.verified:
            # Capability failures return a record instead of raising, so they
            # need the same cleanup: an unverified candidate must never
            # survive where a later activation could mistake it for evidence.
            await self._discard_candidate(candidate)
        return record

    async def discard_candidate(self, candidate: CandidateEnvironment) -> None:
        await self._discard_candidate(candidate)

    def compatibility_context(self) -> dict[str, object]:
        """The exact verification key the current deployment would record."""
        return {
            "platform_version": self._platform_version,
            "mode": self._resolve_mode(),
            "database": self._resolve_database(),
            "os": self._os,
            "feature_config": self._profile.model_dump(),
        }

    async def _discard_candidate(self, candidate: CandidateEnvironment) -> None:
        """Remove a candidate this preflight left unverified; never raise."""
        try:
            await asyncio.to_thread(
                remove_environment, self.root, candidate.environment_id
            )
        except (OSError, StoragePathViolation):
            logger.warning("预检失败后无法清理候选环境")

    async def preflight_candidate(
        self,
        candidate: CandidateEnvironment,
        *,
        source_python: Path | None = None,
        source_version: str | None = None,
    ) -> CompatibilityRecord:
        mode = self._resolve_mode()
        database = self._resolve_database()
        # Never resolve a virtual-environment interpreter: on macOS and Linux
        # ``<venv>/bin/python`` is a symlink to the base interpreter, and
        # resolving it silently drops the venv's site-packages.
        source_python = (
            await asyncio.to_thread(source_python.absolute) if source_python else None
        )
        upgrade = source_python is not None or source_version is not None
        if upgrade and (source_python is None or not source_version):
            raise PreflightError("source_runtime_missing")
        if source_python is not None and not await asyncio.to_thread(
            source_python.is_file
        ):
            raise PreflightError("source_runtime_missing")
        cross_version = bool(
            upgrade
            and source_version is not None
            and source_version != candidate.version
        )
        postgres_admin = self._postgres_admin_url() if database == "postgres" else None
        if database == "postgres" and not postgres_admin:
            raise PreflightIsolationError(
                "PostgreSQL preflight requires a disposable test database"
            )
        source_root: Path | None = None
        candidate_root: Path | None = None
        created_pg_databases: list[tuple[str, str]] = []
        source_plan: _SandboxPlan | None = None
        candidate_plan: _SandboxPlan | None = None
        candidate_fixture: FixtureProvider | None = None
        try:
            if upgrade:
                (
                    source_root,
                    source_plan,
                    created_pg_databases,
                ) = await self._create_source_sandbox(
                    mode, database, source_python, source_version, postgres_admin
                )
            (
                candidate_root,
                candidate_plan,
                candidate_fixture,
                created_pg_databases,
            ) = await self._create_candidate_sandbox(
                mode,
                database,
                candidate,
                source_root=source_root,
                source_plan=source_plan,
                postgres_admin=postgres_admin,
                created_pg_databases=created_pg_databases,
            )
            assert candidate_root is not None and candidate_fixture is not None
            candidate_plan.python = candidate.python
            await self._verify_candidate_isolation(
                candidate_plan,
                source_plan,
                candidate,
            )
            results = await self._run_capabilities(
                candidate_plan,
                candidate,
                source_plan,
                cross_version,
            )
            if source_plan is not None and (
                await asyncio.to_thread(sandbox_manifest, source_plan.root)
                != source_plan.source_manifest
            ):
                raise PreflightIsolationError("Candidate changed the original sandbox")
            counts = await _index_counts(candidate_plan)
            record = CompatibilityRecord(
                platform_version=self._platform_version,
                source_version=source_version if upgrade else None,
                target_version=candidate.version,
                kind="upgrade" if upgrade else "first_install",
                mode=mode,
                database=database,
                os=self._os,
                feature_config=self._profile.model_dump(),
                cross_version=cross_version,
                verified=_verified(results, cross_version=cross_version),
                capabilities=results,
                evidence={
                    "users": 2,
                    "projects": sum(
                        len(engine.projects) for engine in candidate_plan.engines
                    ),
                    "mode": mode,
                    "database": database,
                    "index_counts": counts,
                    "source_manifest_unchanged": source_plan is not None,
                },
            )
            await asyncio.to_thread(self.store.append, record)
            return record
        finally:
            for plan in (candidate_plan, source_plan):
                if plan is not None:
                    await _stop_engines(plan)
                    if plan.fixture is not None:
                        await asyncio.to_thread(plan.fixture.stop)
            if database == "postgres" and created_pg_databases:
                await self._drop_pg_databases(postgres_admin, created_pg_databases)
            for path in (candidate_root, source_root):
                if path is not None:
                    await asyncio.to_thread(remove_sandbox, path)

    async def _create_source_sandbox(
        self,
        mode: Literal["isolated", "shared"],
        database: Literal["sqlite", "postgres"],
        source_python: Path | None,
        source_version: str | None,
        postgres_admin: str | None,
    ) -> tuple[Path, _SandboxPlan, list[tuple[str, str]]]:
        assert source_python is not None and source_version is not None
        root = await asyncio.to_thread(
            lambda: Path(tempfile.mkdtemp(prefix="memora-preflight-source-")).resolve()
        )
        sandbox = await asyncio.to_thread(PreflightSandbox.for_root(root).ensure)
        fixture = FixtureProvider().start()
        plan: _SandboxPlan | None = None
        pg_created: list[tuple[str, str]] = []
        try:
            database_urls: dict[str, str] = {}
            if database == "postgres":
                keys = ["shared"] if mode == "shared" else ["user-a", "user-b"]
                for key in keys:
                    name, url = await self._create_pg_database(postgres_admin)
                    pg_created.append((name, url))
                    database_urls[key] = url
            engines, users, owner_ids = _build_plans(
                sandbox, mode, database, database_urls
            )
            plan = _SandboxPlan(
                root=root,
                sandbox=sandbox,
                mode=mode,
                database=database,
                engines=engines,
                users=users,
                owner_ids=owner_ids,
                fixture=fixture,
                python=source_python,
            )
            await _configure_sandbox(plan, self._profile)
            await self._seed_source(plan, source_python)
            plan.source_manifest = await asyncio.to_thread(sandbox_manifest, root)
            plan.old_project_files = await asyncio.to_thread(
                _capture_project_files, plan
            )
            return root, plan, pg_created
        except BaseException:
            if plan is not None:
                await _stop_engines(plan)
            await asyncio.to_thread(fixture.stop)
            if database == "postgres":
                await self._drop_pg_databases(postgres_admin, pg_created)
            await asyncio.to_thread(remove_sandbox, root)
            raise

    async def _seed_source(self, plan: _SandboxPlan, source_python: Path) -> None:
        async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
            for engine in plan.engines:
                url = await _start_engine(engine, source_python, plan)
                await _sync_registry(client, url)
                rows = await _project_list(client, url)
                expected = _expected_entries(plan, engine)
                if len(rows) != len(expected):
                    raise PreflightError("source_registration_failed")
                by_path = await asyncio.to_thread(_rows_by_path, rows)
                if set(by_path) != set(expected.values()):
                    raise PreflightError("source_registration_failed")
                for project in engine.projects:
                    row = by_path[project.root.resolve()]
                    external = row.get("external_id")
                    internal = row.get("id")
                    if not isinstance(external, str) or type(internal) is not int:
                        raise PreflightError("source_registration_failed")
                    engine.external_ids[project.engine_name] = external
                    engine.internal_ids[project.engine_name] = internal
                    await _wait_for_search(
                        client,
                        url,
                        engine,
                        project,
                        project.token,
                        wait_seconds=self._timeout,
                        interval=self._interval,
                    )
                if engine.engine is not None and engine.engine.port is not None:
                    plan.old_ports.append(engine.engine.port)
                    plan.old_urls.append(engine.engine.url or "")
        await _stop_engines(plan)
        plan.old_fixture_url = plan.fixture.url
        plan.old_fixture_port = plan.fixture.port
        plan.old_ports.append(plan.old_fixture_port or 0)
        plan.old_urls.append(plan.old_fixture_url)
        await asyncio.to_thread(plan.fixture.stop)
        if plan.database == "sqlite":
            for database in _engine_databases(plan):
                if not await asyncio.to_thread(database.is_file):
                    raise PreflightError("source_database_missing")

    async def _create_candidate_sandbox(
        self,
        mode: Literal["isolated", "shared"],
        database: Literal["sqlite", "postgres"],
        candidate: CandidateEnvironment,
        *,
        source_root: Path | None,
        source_plan: _SandboxPlan | None,
        postgres_admin: str | None,
        created_pg_databases: list[tuple[str, str]],
    ) -> tuple[Path, _SandboxPlan, FixtureProvider, list[tuple[str, str]]]:
        root = await asyncio.to_thread(
            lambda: Path(
                tempfile.mkdtemp(prefix="memora-preflight-candidate-")
            ).resolve()
        )
        fixture = FixtureProvider().start()
        try:
            # Copy first and create the sandbox scaffolding afterwards: the copy
            # helper refuses a non-empty destination, which is what keeps a
            # candidate from ever overwriting existing data.
            if source_plan is not None and source_root is not None:
                await asyncio.to_thread(copy_sandbox_tree, source_root, root)
            sandbox = await asyncio.to_thread(PreflightSandbox.for_root(root).ensure)
            database_urls: dict[str, str] = {}
            if database == "postgres":
                keys = ["shared"] if mode == "shared" else ["user-a", "user-b"]
                if source_plan is None:
                    for key in keys:
                        name, url = await self._create_pg_database(postgres_admin)
                        created_pg_databases.append((name, url))
                        database_urls[key] = url
                else:
                    for key in keys:
                        name, url = self._new_pg_url(postgres_admin)
                        database_urls[key] = url
            if source_plan is not None and source_root is not None:
                # Replace copied engine database files/URLs while preserving the
                # original source sandbox untouched.
                replacements = {str(source_root): str(root)}
                if source_plan.old_fixture_port:
                    replacements[f"127.0.0.1:{source_plan.old_fixture_port}"] = (
                        f"127.0.0.1:{fixture.port}"
                    )
                if source_plan.old_fixture_url:
                    replacements[source_plan.old_fixture_url] = fixture.url
                for old_port in source_plan.old_ports:
                    if old_port:
                        replacements[f"127.0.0.1:{old_port}"] = (
                            f"127.0.0.1:{fixture.port}"
                        )
                for old_url in source_plan.old_urls:
                    if old_url and old_url != source_plan.old_fixture_url:
                        replacements[old_url] = fixture.url
                if database == "postgres":
                    keys = ["shared"] if mode == "shared" else ["user-a", "user-b"]
                    source_urls = {
                        key: engine.database_url
                        for key, engine in zip(keys, source_plan.engines, strict=True)
                        if engine.database_url
                    }
                    candidate_urls = dict(database_urls)
                    for key in keys:
                        old_url = source_urls.get(key)
                        new_url = candidate_urls.get(key)
                        if old_url and new_url:
                            replacements[old_url] = new_url
                    for key, old_url in source_urls.items():
                        old_name = make_url(old_url).database
                        new_name = make_url(candidate_urls[key]).database
                        if old_name and new_name:
                            replacements[old_name] = new_name
                    await self._copy_pg_databases(
                        source_urls,
                        candidate_urls,
                        replacements,
                        postgres_admin,
                        created_pg_databases,
                    )
                await asyncio.to_thread(
                    rewrite_sandbox_references,
                    root,
                    replacements,
                    await asyncio.to_thread(
                        _candidate_sqlite_paths, root, source_plan, database
                    ),
                    await asyncio.to_thread(_candidate_config_paths, root, source_plan),
                )
            else:
                engines, users, owner_ids = _build_plans(
                    sandbox, mode, database, database_urls
                )
                plan = _SandboxPlan(
                    root=root,
                    sandbox=sandbox,
                    mode=mode,
                    database=database,
                    engines=engines,
                    users=users,
                    owner_ids=owner_ids,
                    fixture=fixture,
                )
                await _configure_sandbox(plan, self._profile)
                return root, plan, fixture, created_pg_databases
            # Rebuild the plan object against the copied sandbox paths.
            engines = _rebuild_copied_plans(
                sandbox,
                source_plan,
                database_urls,
                database,
            )
            plan = _SandboxPlan(
                root=root,
                sandbox=sandbox,
                mode=mode,
                database=database,
                engines=engines,
                users={
                    label: sandbox.user(owner_id)
                    for label, owner_id in source_plan.owner_ids.items()
                },
                owner_ids=dict(source_plan.owner_ids),
                fixture=fixture,
                old_project_files=source_plan.old_project_files,
            )
            return root, plan, fixture, created_pg_databases
        except BaseException:
            await asyncio.to_thread(fixture.stop)
            await asyncio.to_thread(remove_sandbox, root)
            raise

    async def _verify_candidate_isolation(
        self,
        candidate_plan: _SandboxPlan,
        source_plan: _SandboxPlan | None,
        candidate: CandidateEnvironment,
    ) -> None:
        if source_plan is not None:
            source = await asyncio.to_thread(source_plan.root.resolve)
            target = await asyncio.to_thread(candidate_plan.root.resolve)
            if source == target or source in target.parents or target in source.parents:
                raise PreflightIsolationError("Source and candidate sandboxes overlap")
        forbidden: list[str] = []
        if source_plan is not None:
            forbidden.append(str(source_plan.root))
            forbidden.extend(
                f"127.0.0.1:{port}" for port in source_plan.old_ports if port
            )
            forbidden.extend(url for url in source_plan.old_urls if url)
            if source_plan.database == "postgres":
                forbidden.extend(
                    str(make_url(url).database)
                    for _, url in self._known_pg_urls(source_plan)
                    if make_url(url).database
                )
        config_paths = await asyncio.to_thread(_engine_config_files, candidate_plan)
        for engine in candidate_plan.engines:
            config = await _verify_config(candidate_plan, engine, self._profile)
            await asyncio.to_thread(assert_config_no_references, config, forbidden)
            sandbox_environment(engine.storage, candidate_plan.sandbox)
        await asyncio.to_thread(
            assert_no_references,
            candidate_plan.root,
            forbidden,
            exclude=config_paths,
        )
        if not await asyncio.to_thread(candidate.python.is_file):
            raise PreflightIsolationError("Candidate interpreter is missing")
        # Every candidate config path must stay inside the new root.
        await asyncio.to_thread(_verify_candidate_paths, candidate_plan)

    def _known_pg_urls(self, plan: _SandboxPlan) -> list[tuple[str, str]]:
        return [
            (engine.key, engine.database_url)
            for engine in plan.engines
            if engine.database_url
        ]

    async def _run_capabilities(
        self,
        plan: _SandboxPlan,
        candidate: CandidateEnvironment,
        source_plan: _SandboxPlan | None,
        cross_version: bool,
    ) -> list[CapabilityResult]:
        run = _CapabilityRun()
        ok = await run.check("config_read", lambda: _check_config(plan, self._profile))
        if not ok:
            for name in (
                "engine_start",
                "project_registration",
                "project_isolation",
                "synthetic_write_read",
                "external_file_changes",
                "reindex",
                "fulltext_search",
                "vector_search",
                "hybrid_search",
                "rerank",
                "old_files",
                "attachments",
                "metadata",
            ):
                run.unverified(name, "config_read failed")
            if source_plan is not None:
                run.unverified("cross_version", "config_read failed")
            return run.results
        started = await run.check(
            "engine_start",
            lambda: _check_engine_start(plan, candidate.python),
        )
        if not started:
            for name in (
                "project_registration",
                "project_isolation",
                "synthetic_write_read",
                "external_file_changes",
                "reindex",
                "fulltext_search",
                "vector_search",
                "hybrid_search",
                "rerank",
                "old_files",
                "attachments",
                "metadata",
            ):
                run.unverified(name, "engine_start failed")
            if source_plan is not None:
                run.unverified("cross_version", "engine_start failed")
            return run.results
        registered = await run.check(
            "project_registration",
            lambda: _check_registration(plan),
        )
        if not registered:
            for name in (
                "project_isolation",
                "synthetic_write_read",
                "external_file_changes",
                "reindex",
                "fulltext_search",
                "vector_search",
                "hybrid_search",
                "rerank",
                "old_files",
                "attachments",
                "metadata",
            ):
                run.unverified(name, "project_registration failed")
            if source_plan is not None:
                run.unverified("cross_version", "project_registration failed")
            return run.results
        await run.check(
            "project_isolation",
            lambda: _check_isolation(plan, self._timeout, self._interval),
        )
        await run.check(
            "fulltext_search",
            lambda: _check_fulltext(plan, self._timeout, self._interval),
        )
        await run.check(
            "synthetic_write_read",
            lambda: _check_synthetic_write_read(plan, self._timeout, self._interval),
        )
        await run.check(
            "external_file_changes",
            lambda: _check_external_changes(plan, self._timeout, self._interval),
        )
        reindexed = await run.check(
            "reindex", lambda: _check_reindex(plan, candidate.python)
        )
        if not reindexed:
            for name in ("vector_search", "hybrid_search"):
                run.unverified(name, "reindex failed")
            if self._profile.reranker_enabled:
                run.unverified("rerank", "reindex failed")
            else:
                run.not_applicable(
                    "rerank", "reranker disabled in tested feature profile"
                )
        else:
            await run.check(
                "vector_search",
                lambda: _check_vector_search(plan, self._timeout, self._interval),
            )
            await run.check(
                "hybrid_search",
                lambda: _check_hybrid_search(plan, self._timeout, self._interval),
            )
            if self._profile.reranker_enabled:
                await run.check("rerank", lambda: _check_rerank(plan))
            else:
                run.not_applicable(
                    "rerank", "reranker disabled in tested feature profile"
                )
        old_ev, attachment_ev, metadata_ev = await _check_old_files_safe(
            run, plan, source_plan, plan.old_project_files
        )
        if old_ev is not None:
            if source_plan is None:
                run.not_applicable("old_files", old_ev["reason"])
            else:
                run.add("old_files", CapabilityStatus.PASSED, evidence=old_ev)
        if attachment_ev is not None:
            run.add("attachments", CapabilityStatus.PASSED, evidence=attachment_ev)
        if metadata_ev is not None:
            run.add("metadata", CapabilityStatus.PASSED, evidence=metadata_ev)
        if source_plan is not None:
            if cross_version:
                run.add(
                    "cross_version",
                    CapabilityStatus.PASSED,
                    evidence={"source_differs": True},
                )
            else:
                run.unverified(
                    "cross_version",
                    "source and target versions are identical",
                )
        return run.results

    async def _create_pg_database(self, admin_url: str | None) -> tuple[str, str]:
        if not admin_url:
            raise PreflightIsolationError(
                "PostgreSQL preflight requires a disposable test database"
            )
        import asyncpg

        parsed = make_url(admin_url)
        if parsed.drivername not in {"postgresql", "postgresql+asyncpg"}:
            raise PreflightIsolationError("PostgreSQL admin URL is invalid")
        name = f"memora_preflight_{uuid4().hex}"
        connection = await asyncpg.connect(
            parsed.set(drivername="postgresql").render_as_string(hide_password=False)
        )
        try:
            exists = await connection.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = $1)", name
            )
            if exists:
                raise PreflightIsolationError("PostgreSQL test database already exists")
            await connection.execute(f'CREATE DATABASE "{name}"')
        except asyncpg.PostgresError as error:
            raise PreflightIsolationError(
                "PostgreSQL test database could not be created"
            ) from error
        finally:
            await connection.close()
        url = parsed.set(
            database=name, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        return name, url

    async def _copy_pg_databases(
        self,
        source_urls: dict[str, str],
        candidate_urls: dict[str, str],
        replacements: dict[str, str],
        admin_url: str | None,
        created: list[tuple[str, str]],
    ) -> None:
        if not admin_url:
            raise PreflightIsolationError(
                "PostgreSQL preflight requires a disposable test database"
            )
        import asyncpg

        parsed = make_url(admin_url)
        connection = await asyncpg.connect(
            parsed.set(drivername="postgresql").render_as_string(hide_password=False)
        )
        try:
            for key, source_url in source_urls.items():
                source_name = make_url(source_url).database
                candidate_name = make_url(candidate_urls[key]).database
                if (
                    not source_name
                    or not candidate_name
                    or source_name == candidate_name
                ):
                    raise PreflightIsolationError("PostgreSQL test databases overlap")
                try:
                    await connection.execute(
                        f'CREATE DATABASE "{candidate_name}" TEMPLATE "{source_name}"'
                    )
                    created.append((candidate_name, candidate_urls[key]))
                except asyncpg.PostgresError as error:
                    raise PreflightIsolationError(
                        "PostgreSQL test database could not be copied"
                    ) from error
        finally:
            await connection.close()
        # Rewrite copied text columns in the candidate databases.
        pairs = [(old, new) for old, new in replacements.items() if old and old != new]
        for url in candidate_urls.values():
            connection = await asyncpg.connect(
                make_url(url)
                .set(drivername="postgresql")
                .render_as_string(hide_password=False)
            )
            try:
                columns = await connection.fetch(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND data_type IN "
                    "('text','character varying')"
                )
                for row in columns:
                    table = str(row["table_name"]).replace('"', '""')
                    column = str(row["column_name"]).replace('"', '""')
                    for old, new in pairs:
                        await connection.execute(
                            f'UPDATE "{table}" SET "{column}" = '
                            f'replace("{column}", $1, $2) '
                            f'WHERE position($1 in "{column}") > 0',
                            old,
                            new,
                        )
                for row in columns:
                    table = str(row["table_name"]).replace('"', '""')
                    column = str(row["column_name"]).replace('"', '""')
                    for old, _ in pairs:
                        found = await connection.fetchval(
                            f'SELECT EXISTS(SELECT 1 FROM "{table}" '
                            f'WHERE position($1 in "{column}") > 0)',
                            old,
                        )
                        if found:
                            raise PreflightIsolationError(
                                "PostgreSQL sandbox still references an old location"
                            )
            except asyncpg.PostgresError as error:
                raise PreflightIsolationError(
                    "PostgreSQL sandbox rewrite failed"
                ) from error
            finally:
                await connection.close()

    def _new_pg_url(self, admin_url: str | None) -> tuple[str, str]:
        if not admin_url:
            raise PreflightIsolationError(
                "PostgreSQL preflight requires a disposable test database"
            )
        parsed = make_url(admin_url)
        if parsed.drivername not in {"postgresql", "postgresql+asyncpg"}:
            raise PreflightIsolationError("PostgreSQL admin URL is invalid")
        name = f"memora_preflight_{uuid4().hex}"
        url = parsed.set(
            database=name, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        return name, url

    async def _drop_pg_databases(
        self, admin_url: str | None, databases: list[tuple[str, str]]
    ) -> None:
        if not admin_url:
            return
        import asyncpg

        parsed = make_url(admin_url)
        try:
            connection = await asyncpg.connect(
                parsed.set(drivername="postgresql").render_as_string(
                    hide_password=False
                )
            )
        except (asyncpg.PostgresError, OSError):
            return
        try:
            for name, _ in databases:
                try:
                    await connection.execute(f'DROP DATABASE IF EXISTS "{name}"')
                except asyncpg.PostgresError:
                    continue
        finally:
            await connection.close()


def _rebuild_copied_plans(
    sandbox: PreflightSandbox,
    source_plan: _SandboxPlan,
    database_urls: dict[str, str],
    database: Literal["sqlite", "postgres"],
) -> list[_EnginePlan]:
    users = {
        owner_id: sandbox.user(owner_id) for owner_id in source_plan.owner_ids.values()
    }
    by_key: dict[str, list[_SyntheticProject]] = {}
    for engine in source_plan.engines:
        projects: list[_SyntheticProject] = []
        for project in engine.projects:
            storage = (
                sandbox.shared()
                if source_plan.mode == "shared"
                else users[project.owner_id]
            )
            projects.append(
                _SyntheticProject(
                    platform_id=project.platform_id,
                    owner_id=project.owner_id,
                    directory_name=project.directory_name,
                    engine_name=project.engine_name,
                    token=project.token,
                    title=project.title,
                    root=storage.project_root(project.directory_name)
                    if source_plan.mode != "shared"
                    else sandbox.user(project.owner_id).project_root(
                        project.directory_name
                    ),
                    note_rel=project.note_rel,
                    attachment_rel=project.attachment_rel,
                    empty_dir=project.empty_dir,
                    attachment_bytes=project.attachment_bytes,
                )
            )
        by_key[engine.key] = projects
    if source_plan.mode == "shared":
        shared = sandbox.shared()
        return [
            _EnginePlan(
                key="shared",
                storage=shared,
                projects=by_key["shared"],
                main_root=shared.main_root,
                database_url=database_urls.get("shared"),
            )
        ]
    engines: list[_EnginePlan] = []
    for key in ("user-a", "user-b"):
        owner_id = by_key[key][0].owner_id
        storage = users[owner_id]
        engines.append(
            _EnginePlan(
                key=key,
                storage=storage,
                projects=by_key[key],
                main_root=by_key[key][0].root,
                database_url=database_urls.get(key),
            )
        )
    return engines


def _rows_by_path(
    rows: list[dict[str, object]],
) -> dict[Path, dict[str, object]]:
    return {
        Path(str(row.get("path", ""))).resolve(): row
        for row in rows
        if isinstance(row.get("path"), str)
    }


def _verify_candidate_paths(plan: _SandboxPlan) -> None:
    root = plan.root.resolve()
    for engine in plan.engines:
        for project in engine.projects:
            if root not in project.root.resolve().parents:
                raise PreflightIsolationError("Project path escapes sandbox")
        if plan.mode == "shared" and any(engine.main_root.iterdir()):
            raise PreflightIsolationError("Shared main is not empty")


def _candidate_sqlite_paths(
    root: Path,
    source_plan: _SandboxPlan,
    database: Literal["sqlite", "postgres"],
) -> list[Path]:
    if database != "sqlite":
        return []
    paths: list[Path] = []
    for engine in source_plan.engines:
        try:
            relative = engine.storage.database.resolve().relative_to(
                source_plan.root.resolve()
            )
        except ValueError:
            continue
        paths.append(root / relative)
    return paths


def _candidate_config_paths(root: Path, source_plan: _SandboxPlan) -> list[Path]:
    source_root = source_plan.root.resolve()
    paths: list[Path] = []
    for engine in source_plan.engines:
        try:
            relative = engine.storage.config_file.resolve().relative_to(source_root)
        except ValueError:
            continue
        paths.append(root / relative)
    return paths


def _engine_config_files(plan: _SandboxPlan) -> set[Path]:
    return {engine.storage.config_file.resolve() for engine in plan.engines}


async def _check_engine_start(plan: _SandboxPlan, python: Path) -> dict[str, object]:
    started = 0
    for engine in plan.engines:
        await _start_engine(engine, python, plan)
        started += 1
    return {"engines": started}


async def _check_fulltext(
    plan: _SandboxPlan, wait_seconds: float, interval: float
) -> dict[str, object]:
    projects = 0
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        for engine in plan.engines:
            assert engine.engine is not None and engine.engine.url is not None
            for project in engine.projects:
                await _wait_for_search(
                    client,
                    engine.engine.url,
                    engine,
                    project,
                    project.token,
                    mode="fts",
                    wait_seconds=wait_seconds,
                    interval=interval,
                )
                projects += 1
    return {"projects": projects}


async def _check_old_files_safe(
    run: _CapabilityRun,
    plan: _SandboxPlan,
    source_plan: _SandboxPlan | None,
    old_files: dict[str, dict[str, bytes]],
) -> tuple[
    dict[str, object] | None, dict[str, object] | None, dict[str, object] | None
]:
    try:
        old_ev, attachment_ev, metadata_ev = await asyncio.to_thread(
            _check_old_files, plan, source_plan, old_files
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - capability boundary
        reason = _safe_reason(error)
        run.add("old_files", CapabilityStatus.FAILED, reason)
        run.add("attachments", CapabilityStatus.FAILED, reason)
        run.add("metadata", CapabilityStatus.FAILED, reason)
        return None, None, None
    return old_ev, attachment_ev, metadata_ev
