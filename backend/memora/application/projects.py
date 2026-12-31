"""Workspace-scoped Project lifecycle use cases."""

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import unicodedata
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.application.ports.engine import (
    KnowledgeEngine,
    ProjectRegistrationSpec,
)
from memora.domain.engine import (
    EngineDeploymentMode,
    EngineError,
    EngineScope,
)
from memora.domain.projects import (
    AGENT_PREFIX,
    agent_project_name,
    directory_key,
    validate_agent_name,
    validate_project_name,
)
from memora.infrastructure.db.models import (
    Agent,
    AuditEvent,
    Project,
    ProjectAgentGrant,
    ProjectOwnershipEvidence,
    ProjectReassociationCandidate,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.project_storage import (
    ProjectDirectoryMissing,
    SharedEngineStorage,
    StorageCapabilityUnavailable,
    StorageConflict,
    StoragePathViolation,
    UserStorage,
    candidate_directories,
    candidate_directory_manifest,
    create_project_directory,
    directory_manifest,
    directory_root_identity,
    manifest_root_identity,
    project_directory_occupied,
    project_directory_state,
    relocation_matches,
    rename_project_directory,
    resolve_project_root,
    unmanaged_project_directories,
)
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    shared_name,
    user_storage,
    workspace_storage,
)

logger = logging.getLogger(__name__)


def registry_key(raw: str) -> str:
    """Normalize one engine path so registrations can be compared exactly."""
    return os.path.normcase(str(Path(raw).resolve()))


class ProjectNotFound(Exception):
    """The requested project does not belong to the authenticated workspace."""


class ProjectStorageMissing(Exception):
    pass


class ProjectQuarantined(ProjectStorageMissing):
    """The directory at the registered path is not the proven original."""


class ProjectNameConflict(Exception):
    """The workspace already has a Project with this name."""


class ProjectTargetOccupied(ProjectNameConflict):
    """The target name or managed directory is already occupied."""


class ProjectVersionConflict(Exception):
    """The caller's expected Project revision is stale or the request is reused."""


class ProjectRenameBlocked(Exception):
    """A durable relocation task needs explicit attention before retrying."""


class ProjectRenameUnsupported(Exception):
    """The filesystem cannot perform an atomic no-replace directory move."""


class AgentActive(Exception):
    pass


class DefaultProjectConflict(Exception):
    """The default project cannot be removed until another is selected."""


class ProjectPathViolation(Exception):
    """A persisted project path escapes its Workspace or uses a symlink."""


class ProjectRegistryUnavailable(Exception):
    """Basic Memory's project registry could not be synchronized."""


@dataclass(frozen=True)
class _PreservedProjectEntry:
    """An existing engine entry kept while another project is coordinated."""

    id: str
    state: str
    memory_project_name: str
    root_path: str
    is_default: bool


def search_ids(project_ids: list[str]) -> set[str]:
    try:
        ids = {str(UUID(value)) for value in project_ids}
    except ValueError as error:
        raise ProjectNotFound from error
    if not 1 <= len(ids) <= 32 or len(ids) != len(project_ids):
        raise ProjectNotFound
    return ids


class ProjectService:
    """Coordinate platform Project records and Basic Memory's per-Workspace map."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        data_root: Path,
        *,
        engine: KnowledgeEngine | None = None,
    ) -> None:
        self._sessions = session_factory
        self._data_root = data_root
        if engine is None:
            from memora.infrastructure.engines.factory import default_engine

            engine = default_engine(data_root)
        self._engine: KnowledgeEngine = engine
        self._instance = asyncio.Lock()
        self._owner: asyncio.Task[object] | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._project_locks: dict[str, asyncio.Lock] = {}
        self._publication_scope: contextvars.ContextVar[frozenset[str]] = (
            contextvars.ContextVar("publication_scope", default=frozenset())
        )

    @property
    def engine(self) -> KnowledgeEngine:
        return self._engine

    def _scope(
        self, workspace: Workspace | None = None, *, shared: bool = False
    ) -> EngineScope:
        if shared:
            return self.engine.shared_scope()
        if workspace is None:
            raise ValueError("Workspace is required for an engine scope")
        return self.engine.scope_for_workspace(workspace)

    def _scope_for_storage(
        self, storage: object, *, shared: bool = False
    ) -> EngineScope:
        if shared or isinstance(storage, SharedEngineStorage):
            return self.engine.shared_scope()
        owner = getattr(storage, "owner_id", None)
        home = getattr(storage, "home", None)
        return EngineScope(
            scope_id=str(owner),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(owner) if owner is not None else None,
            workspace_data_dir=str(home) if home is not None else None,
        )

    def _scope_for(
        self,
        workspace: Workspace | None,
        storage: object,
        *,
        shared: bool = False,
    ):
        if shared or workspace is None:
            return self._scope_for_storage(storage, shared=shared)
        return self._scope(workspace)

    async def _config_read(
        self,
        workspace: Workspace | None,
        storage: object,
        *,
        shared: bool = False,
    ) -> dict[str, object]:
        return await self.engine.config.read_raw_config(
            self._scope_for(workspace, storage, shared=shared)
        )

    async def _config_update(
        self,
        workspace: Workspace | None,
        storage: object,
        values: dict[str, object],
        *,
        shared: bool = False,
    ) -> dict[str, object]:
        return await self.engine.config.update_settings(
            self._scope_for(workspace, storage, shared=shared), values
        )

    async def _config_initialize(
        self,
        workspace: Workspace | None,
        storage: object,
        main_root: Path,
        settings: dict[str, str],
        *,
        shared: bool = False,
    ) -> None:
        await self.engine.registry.initialize_scope(
            self._scope_for(workspace, storage, shared=shared), main_root, settings
        )

    async def _registry_rows(
        self,
        workspace: Workspace | None,
        storage: object,
        *,
        shared: bool = False,
    ) -> list[tuple[int, str, str]] | None:
        bindings = await self.engine.registry.read_bindings(
            self._scope_for(workspace, storage, shared=shared)
        )
        if bindings is None:
            return None
        return [
            (
                int(binding.internal_ref)
                if isinstance(binding.internal_ref, int)
                else 0,
                binding.external_id,
                str(binding.root_path),
            )
            for binding in bindings
        ]

    async def _registered_path_keys(
        self,
        workspace: Workspace | None,
        storage: object,
        *,
        shared: bool = False,
    ) -> set[str]:
        return await self.engine.registry.registered_path_keys(
            self._scope_for(workspace, storage, shared=shared)
        )

    def _active(self, workspace: Workspace, storage: object) -> bool:
        return self.engine.runtime.is_running(self._scope(workspace))

    def _running_url(self, workspace: Workspace, storage: object) -> str | None:
        return self.engine.runtime.running_url(self._scope(workspace))

    async def _ensure_runtime(
        self, workspace: Workspace, storage: object
    ) -> dict[str, object]:
        scope = self._scope(workspace)
        status = await self.engine.runtime.ensure_ready(scope)
        url = self.engine.runtime.running_url(scope) if status.running else None
        return {
            "running": status.running,
            "url": url,
            "reason": status.reason,
            "installing": status.installing,
        }

    def _maintenance(self, workspace: Workspace, storage: object):
        return self.engine.runtime.maintenance_session(self._scope(workspace))

    async def _sync_upstream(self, workspace: Workspace) -> None:
        try:
            await self.engine.registry.sync_registry(self._scope(workspace))
        except EngineError as error:
            raise ProjectRegistryUnavailable from error

    async def _relocate_upstream(
        self,
        workspace: Workspace,
        external_id: str,
        target: Path,
    ) -> None:
        try:
            await self.engine.registry.relocate_project(
                self._scope(workspace), external_id, target
            )
        except EngineError as error:
            raise ProjectRegistryUnavailable from error

    async def _index_status(
        self,
        workspace: Workspace,
        external_id: str,
    ) -> dict[str, object] | None:
        try:
            snapshot = await self.engine.registry.index_status(
                self._scope(workspace), external_id
            )
        except (EngineError, OSError, ValueError):
            return None
        return snapshot.to_dict()

    async def _registered_entries(
        self,
        workspace: Workspace | None,
        storage: object,
        *,
        shared: bool = False,
    ) -> dict[str, tuple[str, str]]:
        """Raw registered config entries keyed by normalized path."""
        try:
            entries = await self.engine.registry.registered_entries_by_path_key(
                self._scope_for(workspace, storage, shared=shared)
            )
        except (OSError, ValueError):
            return {}
        return {key: (key, raw) for key, raw in entries.items()}

    @asynccontextmanager
    async def coordinate(self) -> AsyncIterator[None]:
        """Maintenance calls synchronize in the same task. Child tasks cannot inherit ownership."""
        task = asyncio.current_task()
        if not shared_engine() or task is self._owner:
            yield
            return
        async with self._instance:
            self._owner = task
            try:
                yield
            finally:
                self._owner = None

    def storage(self, workspace: Workspace) -> UserStorage | SharedEngineStorage:
        """The storage that owns the engine serving this Workspace right now."""
        return workspace_storage(self._data_root, workspace)

    def user_storage(self, workspace: Workspace) -> UserStorage:
        """This Workspace's own user storage, independent of the engine mode."""
        return user_storage(self._data_root, workspace)

    def publication_include(self) -> set[str]:
        """Project ids explicitly authorized by an in-flight verified move."""
        return set(self._publication_scope.get())

    @contextmanager
    def publication_scope(self, project_ids: set[str]):
        token = self._publication_scope.set(frozenset(project_ids))
        try:
            yield
        finally:
            self._publication_scope.reset(token)

    @asynccontextmanager
    async def project_gate(self, project_id: str) -> AsyncIterator[None]:
        """Serialize a relocation with drains and project-scoped file access."""
        async with self._project_locks.setdefault(str(project_id), asyncio.Lock()):
            yield

    @asynccontextmanager
    async def project_gates(self, project_ids: Sequence[str]) -> AsyncIterator[None]:
        """Hold several project gates in a stable order to avoid deadlocks."""
        async with AsyncExitStack() as stack:
            for project_id in sorted({str(value) for value in project_ids}):
                await stack.enter_async_context(self.project_gate(project_id))
            yield

    async def maintenance_workspaces(self) -> list[Workspace]:
        async with self._sessions() as session:
            return list(await session.scalars(select(Workspace).order_by(Workspace.id)))

    async def prepare_engine(self) -> None:
        """Republish the authorized registry before any engine process starts."""
        marker = SharedEngineStorage.for_root(self._data_root).active_marker
        was_shared = await asyncio.to_thread(marker.is_file)
        shared = shared_engine()
        workspaces = await self.maintenance_workspaces()
        if shared:
            storage = SharedEngineStorage.for_root(self._data_root)
            if not await self._config_read(None, storage, shared=True):
                settings = await self.engine.config.provision_workspace_database(
                    "shared"
                )
                settings.pop("database_name", None)
                await self._config_initialize(
                    None, storage, storage.main_root, settings, shared=True
                )
        else:
            for workspace in workspaces:
                storage = self.user_storage(workspace)
                if "database_backend" not in await self._config_read(
                    workspace, storage
                ):
                    settings = await self.engine.config.provision_workspace_database(
                        workspace.owner_id
                    )
                    settings.pop("database_name", None)
                    await self._config_update(workspace, storage, dict(settings))
        if shared:
            published = await self._publish_all(workspaces, shared=True, reset=True)
            if not published:
                raise ProjectRegistryUnavailable
        else:
            # Independent mode publishes one workspace at a time: each user's
            # configuration must only ever contain that user's own projects,
            # including during a mode switch back from the shared engine.
            failed = False
            for workspace in workspaces:
                if not await self._publish(workspace):
                    failed = True
            if failed:
                # Finish independent publications but never commit a partial
                # mode switch or reset the previous bindings.
                raise ProjectRegistryUnavailable
        if shared != was_shared:
            async with self._sessions() as session:
                for workspace in workspaces:
                    await session.execute(
                        update(Project)
                        .where(Project.workspace_id == workspace.id)
                        .values(memory_project_id=None)
                    )
                    await session.execute(
                        update(Workspace)
                        .where(Workspace.id == workspace.id)
                        .values(sync_pending=True)
                    )
                await session.commit()
            if shared:
                await asyncio.to_thread(marker.touch)
            else:
                await asyncio.to_thread(marker.unlink)

    def lock(self, workspace: Workspace | SharedEngine) -> asyncio.Lock:
        return self.workspace_lock(workspace.id)

    def workspace_lock(self, workspace_id: str) -> asyncio.Lock:
        return self._locks.setdefault(workspace_id, asyncio.Lock())

    @staticmethod
    def _visible(workspace: Workspace):
        """Owner-only scope. Agent policy must be supplied separately."""
        return select(Project).where(
            Project.workspace_id == workspace.id,
            Project.state == "active",
            Project.visibility.in_(
                ("user_private", "agent_private", "workspace_shared")
            ),
        )

    async def owner_search_scope(
        self, workspace: Workspace, project_ids: list[str]
    ) -> list[Project]:
        ids = search_ids(project_ids)
        async with self._sessions() as session:
            projects = list(
                await session.scalars(
                    self._visible(workspace).where(Project.id.in_(ids))
                )
            )
            if len(projects) != len(ids):
                raise ProjectNotFound
            return projects

    async def list_active(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                await session.scalars(
                    self._visible(workspace).order_by(Project.created_at, Project.id)
                )
            )

    @asynccontextmanager
    async def inspect_active(
        self, workspace: Workspace, project_id: str
    ) -> AsyncIterator[tuple[Project, Path | None]]:
        """Keep unavailable projects manageable without scanning their contents."""
        async with self.project_gate(project_id):
            project = await self.get_active(workspace, project_id)
            root = None
            if not await self.rename_task_pending(project.id):
                try:
                    root = await self.project_root(workspace, project)
                except (ProjectStorageMissing, ProjectPathViolation, OSError):
                    # Discovery only. Explicit content access must still fail.
                    root = None
            yield project, root

    async def list_archived(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                (
                    await session.scalars(
                        select(Project)
                        .where(
                            Project.workspace_id == workspace.id,
                            Project.state == "deleted",
                        )
                        .order_by(Project.created_at, Project.id)
                    )
                ).all()
            )

    async def get_active(self, workspace: Workspace, project_id: str | None) -> Project:
        query = self._visible(workspace)
        if project_id is None:
            query = query.where(Project.is_default.is_(True))
        else:
            try:
                query = query.where(Project.id == str(UUID(project_id)))
            except (ValueError, TypeError) as error:
                raise ProjectNotFound from error
        async with self._sessions() as session:
            project = await session.scalar(query)
        if project is None:
            raise ProjectNotFound
        return project

    async def _commit(self, session: AsyncSession, workspace: Workspace) -> None:
        await session.execute(
            update(Workspace)
            .where(Workspace.id == workspace.id)
            .values(sync_pending=True)
        )
        await session.commit()

    async def create(
        self,
        workspace: Workspace,
        raw_name: str,
        request_id: str | None = None,
        *,
        shared: bool = False,
        agent_request: str | None = None,
    ) -> Project:
        async with self.coordinate(), self.lock(workspace):
            # Validate the caller's raw text before adding any fixed prefix.
            validate_project_name(raw_name)
            existing = await self._all_for_workspace(workspace)
            agent = None
            if agent_request:
                name = agent_project_name(raw_name)
                async with self._sessions() as session:
                    previous = await session.scalar(
                        select(Agent).where(
                            Agent.workspace_id == workspace.id,
                            Agent.request_id == agent_request,
                        )
                    )
                if previous:
                    for item in existing:
                        if item.owner_agent_id == previous.id and item.name == name:
                            return item
                    raise ProjectNameConflict
                agent = Agent(
                    id=str(uuid4()),
                    workspace_id=workspace.id,
                    # The Agent keeps its own display name; only the Project
                    # carries the fixed prefix.
                    name=validate_project_name(raw_name),
                    status="active",
                    request_id=agent_request,
                )
            else:
                name = validate_project_name(raw_name)
                if request_id:
                    for item in existing:
                        if item.request_id == request_id:
                            if (
                                shared != (item.visibility == "workspace_shared")
                                or item.name != name
                                or item.state != "active"
                            ):
                                raise ProjectNameConflict
                            return item
            if any(item.name.casefold() == name.casefold() for item in existing):
                raise ProjectNameConflict

            project_id = str(uuid4())
            storage = self.user_storage(workspace)
            try:
                root = await asyncio.to_thread(create_project_directory, storage, name)
                manifest = await asyncio.to_thread(directory_manifest, root)
            except StorageConflict as error:
                raise ProjectNameConflict from error
            except StoragePathViolation as error:
                raise ProjectPathViolation from error
            project = Project(
                id=project_id,
                workspace_id=workspace.id,
                name=name,
                memory_project_name=f"p_{project_id}",
                root_path=str(root),
                directory_name=name,
                directory_key=directory_key(name),
                owner_agent_id=agent.id if agent else None,
                is_default=agent is None
                and not any(item.state == "active" for item in existing),
                visibility="agent_private"
                if agent
                else "workspace_shared"
                if shared
                else "user_private",
                state="active",
                request_id=request_id,
            )
            try:
                async with self._sessions() as session:
                    if agent:
                        session.add(agent)
                        await session.flush()
                        session.add(
                            AuditEvent(
                                workspace_id=workspace.id,
                                actor_id=workspace.owner_id,
                                actor_type="user",
                                project_id=project.id,
                                action="agent.create",
                                result="success",
                            )
                        )
                    if shared:
                        session.add(
                            AuditEvent(
                                workspace_id=workspace.id,
                                actor_id=workspace.owner_id,
                                actor_type="user",
                                project_id=project.id,
                                action="share",
                                result="success",
                            )
                        )
                    session.add(project)
                    await session.flush()
                    session.add(
                        ProjectOwnershipEvidence(
                            workspace_id=workspace.id,
                            project_id=project.id,
                            directory_name=name,
                            manifest=manifest,
                            updated_at=datetime.now(UTC),
                        )
                    )
                    await self._commit(session, workspace)
            except (SQLAlchemyError, asyncio.CancelledError) as error:
                # Only discard an empty directory after a confirmed rollback.
                async with self._sessions() as check:
                    if not await check.scalar(
                        select(Project.id).where(
                            Project.workspace_id == workspace.id,
                            Project.id == project.id,
                        )
                    ):
                        await asyncio.to_thread(root.rmdir)
                if isinstance(error, IntegrityError):
                    raise ProjectNameConflict from error
                raise
            await self._publish(workspace)
            return await self.get_active(workspace, project_id)

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _manifest_files(manifest: str) -> dict[str, tuple[str, int]] | None:
        """Return indexed-relevant file proofs, or None when the manifest is invalid."""
        try:
            value = json.loads(manifest)
            rows = value.get("files") if isinstance(value, dict) else None
            if not isinstance(rows, list):
                return None
            files: dict[str, tuple[str, int]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    return None
                path = row.get("path")
                digest = row.get("sha256")
                size = row.get("size")
                if (
                    not isinstance(path, str)
                    or not isinstance(digest, str)
                    or not isinstance(size, int)
                    or isinstance(size, bool)
                ):
                    return None
                normalized = unicodedata.normalize("NFC", path)
                if normalized in files:
                    return None
                files[normalized] = (digest.lower(), size)
            return files
        except (TypeError, ValueError):
            return None

    @classmethod
    def _index_checkpoint_matches(
        cls, status: dict[str, object], manifest: str
    ) -> bool:
        """Prove Basic Memory finished normalizing exactly this directory state."""
        files = cls._manifest_files(manifest)
        if files is None:
            return False
        phase = status.get("phase")
        observed = status.get("observed_files")
        total = status.get("total_files")
        on_disk = status.get("files_on_disk")
        if (
            not isinstance(observed, dict)
            or not isinstance(total, int)
            or isinstance(total, bool)
            or not isinstance(on_disk, int)
            or isinstance(on_disk, bool)
            or total != on_disk
            or total != len(observed)
        ):
            return False
        if phase == "never_indexed":
            return total == 0 and not observed and not files
        if phase != "idle" or not status.get("last_indexed_at"):
            return False
        stages = status.get("stages")
        if not isinstance(stages, dict):
            return False
        for name in ("files", "relations", "embeddings"):
            stage = stages.get(name)
            if (
                not isinstance(stage, dict)
                or stage.get("phase") != "idle"
                or stage.get("pending") != 0
            ):
                return False
        observed_paths: set[str] = set()
        for raw_path, proof in observed.items():
            if not isinstance(raw_path, str) or not isinstance(proof, dict):
                return False
            normalized = unicodedata.normalize("NFC", raw_path)
            observed_paths.add(normalized)
            expected = files.get(normalized)
            checksum = proof.get("checksum")
            size = proof.get("size")
            if (
                expected is None
                or not isinstance(checksum, str)
                or not isinstance(size, int)
                or isinstance(size, bool)
                or expected != (checksum.lower(), size)
            ):
                return False
        # The observed snapshot must be exactly the recorded file set. A file
        # present in the manifest but never observed means the recorded evidence
        # holds content the directory no longer contains, so it must not be
        # adopted (unknown added/removed files require an explicit refresh).
        return observed_paths == set(files)

    async def _bound_memory_id(
        self, workspace: Workspace, project: Project, root: Path
    ) -> str | None:
        rows = await self._registry_rows(workspace, self.storage(workspace))
        if rows is None:
            return None
        key = registry_key(str(root))
        matches = [external for _, external, path in rows if registry_key(path) == key]
        if len(matches) != 1:
            return None
        external = matches[0]
        try:
            normalized = str(UUID(external))
        except (TypeError, ValueError):
            return None
        if project.memory_project_id and project.memory_project_id != normalized:
            return None
        return normalized

    async def refresh_ownership_evidence(
        self, workspace_id: str, project_id: str
    ) -> bool:
        """Capture directory ownership only at a trusted, quiescent checkpoint.

        A live Basic Memory engine may rewrite Markdown metadata during its first
        index pass, so the new directory manifest is only published as evidence
        after the engine reports a fully idle index over that exact snapshot.
        Without a live engine there is no concurrent writer and the evidence is
        captured immediately, preserving offline behavior.
        """
        try:
            normalized_workspace = str(UUID(workspace_id))
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError):
            return False
        async with self._sessions() as session:
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == normalized_workspace,
                    Project.id == normalized_id,
                )
            )
            if project is None or project.state != "active":
                return False
            workspace = await session.scalar(
                select(Workspace).where(Workspace.id == normalized_workspace)
            )
            if workspace is None:
                return False
            pending = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id == normalized_workspace,
                    ProjectRenameTask.project_id == normalized_id,
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
            if pending is not None:
                return False
        try:
            root = await self.project_root(workspace, project)
            manifest = await asyncio.to_thread(directory_manifest, root)
        except (
            ProjectPathViolation,
            ProjectStorageMissing,
            StorageConflict,
            StoragePathViolation,
            ValueError,
            OSError,
        ):
            return False
        async with self._sessions() as session:
            current = await session.scalar(
                select(Project).where(
                    Project.workspace_id == normalized_workspace,
                    Project.id == normalized_id,
                    Project.state == "active",
                )
            )
            if (
                current is None
                or current.revision != project.revision
                or current.directory_name != project.directory_name
                or current.root_path != project.root_path
            ):
                return False
            unresolved = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id == normalized_workspace,
                    ProjectRenameTask.project_id == normalized_id,
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
            if unresolved is not None:
                return False
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                    ProjectOwnershipEvidence.project_id == normalized_id,
                )
            )
            now = datetime.now(UTC)
            if evidence is None:
                session.add(
                    ProjectOwnershipEvidence(
                        workspace_id=normalized_workspace,
                        project_id=normalized_id,
                        directory_name=project.directory_name or "",
                        manifest=manifest,
                        updated_at=now,
                    )
                )
                await session.commit()
                return True
            if evidence.quarantined_at is not None:
                return False
            previous_identity = manifest_root_identity(evidence.manifest)
            current_identity = manifest_root_identity(manifest)
            if (
                previous_identity is not None
                and current_identity is not None
                and previous_identity != current_identity
            ):
                evidence.quarantined_at = now
                evidence.quarantine_reason = "directory_replaced"
                evidence.updated_at = now
                await session.commit()
                return False
            needs_checkpoint = (
                evidence.manifest != manifest
                or evidence.pending_checkpoint_at is not None
            )
            if not needs_checkpoint:
                evidence.directory_name = project.directory_name or ""
                evidence.updated_at = now
                await session.commit()
                return True
            old_manifest = evidence.manifest
            old_pending = evidence.pending_checkpoint_at
        runtime_url = self._running_url(workspace, self.storage(workspace))
        # Offline is not proof that a deferred snapshot is quiescent: once a
        # checkpoint has been deferred, only a live engine reporting a fully
        # idle index over that exact snapshot may adopt it.
        approved = runtime_url is None and old_pending is None
        if runtime_url is not None:
            external = await self._bound_memory_id(workspace, project, root)
            if external is not None:
                status = await self._index_status(workspace, external)
                if status is not None and self._index_checkpoint_matches(
                    status, manifest
                ):
                    try:
                        after = await asyncio.to_thread(directory_manifest, root)
                    except (
                        ProjectStorageMissing,
                        StorageConflict,
                        StoragePathViolation,
                        ValueError,
                        OSError,
                    ):
                        after = None
                    approved = after == manifest
        async with self._sessions() as session:
            current = await session.scalar(
                select(Project).where(
                    Project.workspace_id == normalized_workspace,
                    Project.id == normalized_id,
                    Project.state == "active",
                )
            )
            if (
                current is None
                or current.revision != project.revision
                or current.directory_name != project.directory_name
                or current.root_path != project.root_path
            ):
                return False
            unresolved = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id == normalized_workspace,
                    ProjectRenameTask.project_id == normalized_id,
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
            if unresolved is not None:
                return False
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                    ProjectOwnershipEvidence.project_id == normalized_id,
                )
            )
            if (
                evidence is None
                or evidence.quarantined_at is not None
                or evidence.manifest != old_manifest
                or evidence.pending_checkpoint_at != old_pending
            ):
                return False
            now = datetime.now(UTC)
            previous_identity = manifest_root_identity(evidence.manifest)
            current_identity = manifest_root_identity(manifest)
            if (
                previous_identity is not None
                and current_identity is not None
                and previous_identity != current_identity
            ):
                evidence.quarantined_at = now
                evidence.quarantine_reason = "directory_replaced"
                evidence.updated_at = now
                await session.commit()
                return False
            if not approved:
                if evidence.pending_checkpoint_at is None:
                    evidence.pending_checkpoint_at = now
                    evidence.updated_at = now
                    await session.commit()
                return False
            evidence.directory_name = project.directory_name or ""
            evidence.manifest = manifest
            evidence.pending_checkpoint_at = None
            evidence.updated_at = now
            await session.commit()
        return True

    async def finalize_ownership_checkpoint(
        self, workspace_id: str, project_id: str
    ) -> bool:
        """Finalize a deferred evidence capture once Basic Memory is idle."""
        try:
            normalized_workspace = str(UUID(workspace_id))
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError):
            return False
        async with self._sessions() as session:
            workspace = await session.scalar(
                select(Workspace).where(Workspace.id == normalized_workspace)
            )
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == normalized_workspace,
                    Project.id == normalized_id,
                    Project.state == "active",
                )
            )
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                    ProjectOwnershipEvidence.project_id == normalized_id,
                )
            )
        if (
            workspace is None
            or project is None
            or evidence is None
            or evidence.quarantined_at is not None
            or evidence.pending_checkpoint_at is None
        ):
            return False
        async with (
            self.lock(workspace),
            self.project_gate(normalized_id),
        ):
            async with self._sessions() as session:
                current = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == normalized_workspace,
                        Project.id == normalized_id,
                        Project.state == "active",
                    )
                )
                unresolved = await session.scalar(
                    select(ProjectRenameTask.id)
                    .where(
                        ProjectRenameTask.workspace_id == normalized_workspace,
                        ProjectRenameTask.project_id == normalized_id,
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                    .limit(1)
                )
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                        ProjectOwnershipEvidence.project_id == normalized_id,
                    )
                )
            if (
                current is None
                or unresolved is not None
                or evidence is None
                or evidence.quarantined_at is not None
                or evidence.pending_checkpoint_at is None
            ):
                return False
            try:
                root = await self.project_root(workspace, current)
                manifest = await asyncio.to_thread(directory_manifest, root)
            except (
                ProjectPathViolation,
                ProjectStorageMissing,
                StorageConflict,
                StoragePathViolation,
                ValueError,
                OSError,
            ):
                return False
            runtime_url = self._running_url(workspace, self.storage(workspace))
            # Finalizing a deferred checkpoint always requires a live engine to
            # prove the index is idle over this exact snapshot. Offline never
            # approves: a stopped engine says nothing about what it will rewrite.
            approved = False
            if runtime_url is not None:
                external = await self._bound_memory_id(workspace, current, root)
                if external is not None:
                    status = await self._index_status(workspace, external)
                    if status is not None and self._index_checkpoint_matches(
                        status, manifest
                    ):
                        try:
                            after = await asyncio.to_thread(directory_manifest, root)
                        except (
                            ProjectStorageMissing,
                            StorageConflict,
                            StoragePathViolation,
                            ValueError,
                            OSError,
                        ):
                            after = None
                        approved = after == manifest
            if not approved:
                return False
            async with self._sessions() as session:
                current = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == normalized_workspace,
                        Project.id == normalized_id,
                        Project.state == "active",
                    )
                )
                if (
                    current is None
                    or current.revision != project.revision
                    or current.directory_name != project.directory_name
                    or current.root_path != project.root_path
                ):
                    return False
                unresolved = await session.scalar(
                    select(ProjectRenameTask.id)
                    .where(
                        ProjectRenameTask.workspace_id == normalized_workspace,
                        ProjectRenameTask.project_id == normalized_id,
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                    .limit(1)
                )
                if unresolved is not None:
                    return False
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                        ProjectOwnershipEvidence.project_id == normalized_id,
                    )
                )
                if (
                    evidence is None
                    or evidence.quarantined_at is not None
                    or evidence.pending_checkpoint_at is None
                ):
                    return False
                now = datetime.now(UTC)
                previous_identity = manifest_root_identity(evidence.manifest)
                current_identity = manifest_root_identity(manifest)
                if (
                    previous_identity is not None
                    and current_identity is not None
                    and previous_identity != current_identity
                ):
                    evidence.quarantined_at = now
                    evidence.quarantine_reason = "directory_replaced"
                    evidence.updated_at = now
                    await session.commit()
                    return False
                evidence.directory_name = current.directory_name or ""
                evidence.manifest = manifest
                evidence.pending_checkpoint_at = None
                evidence.updated_at = now
                await session.commit()
            return True

    async def finalize_pending_checkpoints(self) -> None:
        """Retry every deferred ownership checkpoint without blocking others."""
        async with self._sessions() as session:
            rows = list(
                (
                    await session.execute(
                        select(
                            ProjectOwnershipEvidence.workspace_id,
                            ProjectOwnershipEvidence.project_id,
                        )
                        .join(
                            Project,
                            (
                                Project.workspace_id
                                == ProjectOwnershipEvidence.workspace_id
                            )
                            & (Project.id == ProjectOwnershipEvidence.project_id),
                        )
                        .where(
                            ProjectOwnershipEvidence.pending_checkpoint_at.is_not(None),
                            ProjectOwnershipEvidence.quarantined_at.is_(None),
                            Project.state == "active",
                        )
                    )
                ).all()
            )
        for workspace_id, project_id in rows:
            try:
                await self.finalize_ownership_checkpoint(workspace_id, project_id)
            except (ProjectPathViolation, ProjectStorageMissing, OSError, ValueError):
                continue

    async def reconcile_ownership_evidence(self) -> None:
        """Defer a trusted snapshot for Basic Memory's own metadata rewrite.

        A project created while the engine was offline records evidence at
        creation time, yet Basic Memory rewrites Markdown metadata during its
        first index pass. Without this pass that project's evidence would stay
        stale and a later external rename would find zero candidates. For every
        active, trusted snapshot this opens a deferred checkpoint whenever the
        directory still holds exactly the same files but their content changed
        while a live engine can verify the result. Added or removed files are
        never folded in: an unknown file requires an explicit ownership refresh,
        so this never incorporates content the platform did not write. The
        deferred snapshot is only adopted by the idle-index verification in
        :meth:`finalize_pending_checkpoints`.
        """
        if self._sessions is None:
            return
        async with self._sessions() as session:
            rows = list(
                (
                    await session.execute(
                        select(
                            ProjectOwnershipEvidence.workspace_id,
                            ProjectOwnershipEvidence.project_id,
                        )
                        .join(
                            Project,
                            (
                                Project.workspace_id
                                == ProjectOwnershipEvidence.workspace_id
                            )
                            & (Project.id == ProjectOwnershipEvidence.project_id),
                        )
                        .where(
                            ProjectOwnershipEvidence.pending_checkpoint_at.is_(None),
                            ProjectOwnershipEvidence.quarantined_at.is_(None),
                            Project.state == "active",
                        )
                    )
                ).all()
            )
        for workspace_id, project_id in rows:
            try:
                await self._defer_first_index_checkpoint(workspace_id, project_id)
            except (
                ProjectPathViolation,
                ProjectStorageMissing,
                StorageConflict,
                StoragePathViolation,
                OSError,
                ValueError,
            ):
                continue

    async def _defer_first_index_checkpoint(
        self, workspace_id: str, project_id: str
    ) -> None:
        """Open a deferred checkpoint for a same-file-set metadata rewrite."""
        try:
            normalized_workspace = str(UUID(workspace_id))
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError):
            return
        async with self._sessions() as session:
            workspace = await session.scalar(
                select(Workspace).where(Workspace.id == normalized_workspace)
            )
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == normalized_workspace,
                    Project.id == normalized_id,
                    Project.state == "active",
                )
            )
            if workspace is None or project is None:
                return
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                    ProjectOwnershipEvidence.project_id == normalized_id,
                )
            )
            unresolved = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id == normalized_workspace,
                    ProjectRenameTask.project_id == normalized_id,
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
        if (
            evidence is None
            or evidence.quarantined_at is not None
            or evidence.pending_checkpoint_at is not None
            or unresolved is not None
        ):
            return
        # Only a live engine can rewrite Markdown, and only a live engine can
        # later prove the rewrite settled. A stopped engine is not a writer.
        if self._running_url(workspace, self.storage(workspace)) is None:
            return
        try:
            root = await self.project_root(workspace, project)
            manifest = await asyncio.to_thread(directory_manifest, root)
        except (
            ProjectPathViolation,
            ProjectStorageMissing,
            StorageConflict,
            StoragePathViolation,
            ValueError,
            OSError,
        ):
            return
        if manifest == evidence.manifest:
            return
        recorded = self._manifest_files(evidence.manifest)
        current = self._manifest_files(manifest)
        if recorded is None or current is None or set(recorded) != set(current):
            # Same file paths with changed content is Basic Memory's metadata
            # rewrite; any added or removed file is unknown content and stays
            # untrusted until an explicit refresh, never auto-adopted here.
            return
        recorded_manifest = evidence.manifest
        async with self._sessions() as session:
            current_evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == normalized_workspace,
                    ProjectOwnershipEvidence.project_id == normalized_id,
                )
            )
            if (
                current_evidence is None
                or current_evidence.quarantined_at is not None
                or current_evidence.pending_checkpoint_at is not None
                or current_evidence.manifest != recorded_manifest
            ):
                return
            now = datetime.now(UTC)
            current_evidence.pending_checkpoint_at = now
            current_evidence.updated_at = now
            await session.commit()

    async def reassociation_candidates(
        self, workspace: Workspace, project_id: str
    ) -> list[dict[str, str]]:
        """List only matching, unoccupied direct child directories by proof."""
        try:
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError) as error:
            raise ProjectNotFound from error
        try:
            await self.finalize_ownership_checkpoint(workspace.id, normalized_id)
        except ProjectPathViolation:
            return []
        async with (
            self.coordinate(),
            self.lock(workspace),
            self.project_gate(normalized_id),
        ):
            project = await self.get_active(workspace, normalized_id)
            if await self._pending_task_for_project(workspace, normalized_id):
                return []
            async with self._sessions() as session:
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == workspace.id,
                        ProjectOwnershipEvidence.project_id == normalized_id,
                    )
                )
                tasks = list(
                    (
                        await session.scalars(
                            select(ProjectRenameTask).where(
                                ProjectRenameTask.workspace_id == workspace.id,
                                ProjectRenameTask.stage.in_(
                                    (
                                        "prepared",
                                        "directory_moved",
                                        "committed",
                                        "blocked",
                                    )
                                ),
                            )
                        )
                    ).all()
                )
            if (
                evidence is None
                or evidence.directory_name != project.directory_name
                or not project.directory_name
            ):
                return []
            storage = self.user_storage(workspace)
            try:
                state = await asyncio.to_thread(
                    project_directory_state, storage, project.directory_name
                )
            except (OSError, ValueError):
                return []
            if evidence.quarantined_at is None:
                if state != "missing":
                    return []
            elif state not in {"missing", "exists"}:
                return []
            blocked_keys = {
                item.directory_key
                for item in await self._all_for_workspace(workspace)
                if item.id != normalized_id and item.directory_key
            }
            blocked_names = {
                name
                for task in tasks
                if task.project_id != normalized_id
                for name in (task.target_directory, task.temporary_directory)
                if name
            }
            try:
                entries = await asyncio.to_thread(candidate_directories, storage)
            except (OSError, StorageConflict, StoragePathViolation, ValueError):
                return []
            matches: list[tuple[str, str]] = []
            for name in entries:
                if directory_key(name) in blocked_keys or name in blocked_names:
                    continue
                try:
                    manifest = await asyncio.to_thread(
                        candidate_directory_manifest, storage, name
                    )
                except (OSError, StorageConflict, StoragePathViolation, ValueError):
                    continue
                if manifest is None or manifest != evidence.manifest:
                    continue
                matches.append((name, manifest))
            if not matches:
                return []
            expires_at = datetime.now(UTC) + timedelta(seconds=300)
            listed: list[dict[str, str]] = []
            async with self._sessions() as session:
                for name, manifest in matches:
                    candidate = ProjectReassociationCandidate(
                        id=str(uuid4()),
                        workspace_id=workspace.id,
                        project_id=normalized_id,
                        directory_name=name,
                        directory_key=directory_key(name),
                        manifest=manifest,
                        created_at=datetime.now(UTC),
                        expires_at=expires_at,
                    )
                    session.add(candidate)
                    listed.append(
                        {
                            "candidate_id": candidate.id,
                            "name": name,
                            "expires_at": expires_at.isoformat(),
                        }
                    )
                await session.commit()
            return listed

    async def _reassociate_intact(
        self, workspace: Workspace, task: ProjectRenameTask
    ) -> bool:
        if task.operation != "reassociate" or not task.candidate_id:
            return False
        async with self._sessions() as session:
            candidate = await session.get(
                ProjectReassociationCandidate, task.candidate_id
            )
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == workspace.id,
                    ProjectOwnershipEvidence.project_id == task.project_id,
                )
            )
        return (
            candidate is not None
            and candidate.workspace_id == workspace.id
            and candidate.project_id == task.project_id
            and candidate.directory_name == task.target_directory
            and candidate.manifest == task.manifest
            and candidate.consumed_at is not None
            and evidence is not None
            and evidence.directory_name == task.target_directory
            and evidence.manifest == task.manifest
        )

    async def reassociate(
        self,
        workspace: Workspace,
        project_id: str,
        candidate_id: str,
        *,
        expected_version: int,
        request_id: str,
    ) -> Project:
        """Bind one proven, short-lived candidate without moving any files."""
        try:
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError) as error:
            raise ProjectNotFound from error
        try:
            normalized_candidate = str(UUID(candidate_id))
        except (ValueError, TypeError) as error:
            raise ProjectRenameBlocked from error
        async with (
            self.coordinate(),
            self.lock(workspace),
            self.project_gate(normalized_id),
        ):
            project = await self.get_active(workspace, normalized_id)
            pending_for_project = await self._pending_task_for_project(
                workspace, normalized_id
            )
            existing = await self._task_for_request(workspace, request_id)
            if pending_for_project is not None and (
                existing is None or pending_for_project.id != existing.id
            ):
                raise ProjectRenameBlocked
            if existing is not None:
                if (
                    existing.operation != "reassociate"
                    or existing.project_id != project.id
                    or str(existing.candidate_id or "") != normalized_candidate
                ):
                    raise ProjectVersionConflict
                if existing.stage == "completed":
                    return self._detached_project(existing)
                if existing.stage == "blocked":
                    raise ProjectRenameBlocked
                if existing.stage == "committed":
                    if not await self._finish_committed_task(workspace, existing):
                        raise ProjectRegistryUnavailable
                    refreshed = await self._task_for_request(workspace, request_id)
                    if refreshed is None:
                        raise ProjectRenameBlocked
                    if refreshed.stage == "blocked":
                        raise ProjectRenameBlocked
                    if refreshed.stage != "completed":
                        raise ProjectRegistryUnavailable
                    return self._detached_project(refreshed)
                await self._recover_task_locked(workspace, existing.id)
                refreshed = await self._task_for_request(workspace, request_id)
                if refreshed is not None and refreshed.stage == "completed":
                    return self._detached_project(refreshed)
                raise ProjectRenameBlocked
            if project.revision != expected_version:
                raise ProjectVersionConflict
            async with self._sessions() as session:
                candidate = await session.scalar(
                    select(ProjectReassociationCandidate).where(
                        ProjectReassociationCandidate.id == normalized_candidate,
                        ProjectReassociationCandidate.workspace_id == workspace.id,
                        ProjectReassociationCandidate.project_id == normalized_id,
                    )
                )
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == workspace.id,
                        ProjectOwnershipEvidence.project_id == normalized_id,
                    )
                )
            now = datetime.now(UTC)
            if (
                candidate is None
                or evidence is None
                or candidate.consumed_at is not None
                or self._utc(candidate.expires_at) <= now
                or candidate.directory_key != directory_key(candidate.directory_name)
                or evidence.directory_name != project.directory_name
                or evidence.manifest != candidate.manifest
            ):
                raise ProjectRenameBlocked
            if not project.directory_name:
                raise ProjectRenameBlocked
            storage = self.user_storage(workspace)
            runtime_storage = self.storage(workspace)
            try:
                old_state = await asyncio.to_thread(
                    project_directory_state,
                    storage,
                    project.directory_name,
                )
            except (OSError, ValueError) as error:
                raise ProjectRenameBlocked from error
            if old_state != "missing" and not (
                evidence.quarantined_at is not None and old_state == "exists"
            ):
                raise ProjectRenameBlocked
            target_key = candidate.directory_key
            records = await self._all_for_workspace(workspace)
            if any(
                item.id != normalized_id and item.directory_key == target_key
                for item in records
            ):
                raise ProjectRenameBlocked
            async with self._sessions() as session:
                other_tasks = list(
                    (
                        await session.scalars(
                            select(ProjectRenameTask).where(
                                ProjectRenameTask.workspace_id == workspace.id,
                                ProjectRenameTask.project_id != normalized_id,
                                ProjectRenameTask.stage.in_(
                                    (
                                        "prepared",
                                        "directory_moved",
                                        "committed",
                                        "blocked",
                                    )
                                ),
                            )
                        )
                    ).all()
                )
            if any(
                candidate.directory_name
                in {task.target_directory, task.temporary_directory}
                for task in other_tasks
            ):
                raise ProjectRenameBlocked
            manifest = await asyncio.to_thread(
                candidate_directory_manifest,
                storage,
                candidate.directory_name,
            )
            if (
                manifest is None
                or manifest != candidate.manifest
                or manifest != evidence.manifest
            ):
                raise ProjectRenameBlocked
            source_root = storage.project_root(project.directory_name)
            if str(source_root) != project.root_path:
                raise ProjectRenameBlocked
            external = await self._source_binding(workspace, project, source_root)
            was_running = self._active(workspace, runtime_storage)
            target_path = storage.project_root(candidate.directory_name)
            async with AsyncExitStack() as stack:
                try:
                    await stack.enter_async_context(
                        self._maintenance(workspace, runtime_storage)
                    )
                except RuntimeError as error:
                    raise ProjectRenameBlocked from error
                async with self._sessions() as session:
                    project_row = await session.scalar(
                        select(Project).where(
                            Project.workspace_id == workspace.id,
                            Project.id == normalized_id,
                            Project.state == "active",
                        )
                    )
                    candidate_row = await session.scalar(
                        select(ProjectReassociationCandidate).where(
                            ProjectReassociationCandidate.id == normalized_candidate,
                            ProjectReassociationCandidate.workspace_id == workspace.id,
                            ProjectReassociationCandidate.project_id == normalized_id,
                        )
                    )
                    evidence_row = await session.scalar(
                        select(ProjectOwnershipEvidence).where(
                            ProjectOwnershipEvidence.workspace_id == workspace.id,
                            ProjectOwnershipEvidence.project_id == normalized_id,
                        )
                    )
                    if project_row is None or project_row.revision != expected_version:
                        raise ProjectVersionConflict
                    now = datetime.now(UTC)
                    if (
                        candidate_row is None
                        or evidence_row is None
                        or candidate_row.consumed_at is not None
                        or self._utc(candidate_row.expires_at) <= now
                        or candidate_row.directory_name != candidate.directory_name
                        or candidate_row.manifest != evidence_row.manifest
                        or evidence_row.manifest != manifest
                        or evidence_row.directory_name != project_row.directory_name
                    ):
                        raise ProjectRenameBlocked
                    old_state = await asyncio.to_thread(
                        project_directory_state,
                        storage,
                        project_row.directory_name or "",
                    )
                    if old_state != "missing" and not (
                        evidence_row.quarantined_at is not None
                        and old_state == "exists"
                    ):
                        raise ProjectRenameBlocked
                    confirmed = await asyncio.to_thread(
                        candidate_directory_manifest,
                        storage,
                        candidate_row.directory_name,
                    )
                    if confirmed is None or confirmed != manifest:
                        raise ProjectRenameBlocked
                    others = list(
                        (
                            await session.scalars(
                                select(Project).where(
                                    Project.workspace_id == workspace.id,
                                    Project.id != normalized_id,
                                )
                            )
                        ).all()
                    )
                    if any(item.directory_key == target_key for item in others):
                        raise ProjectRenameBlocked
                    other_tasks = list(
                        (
                            await session.scalars(
                                select(ProjectRenameTask).where(
                                    ProjectRenameTask.workspace_id == workspace.id,
                                    ProjectRenameTask.project_id != normalized_id,
                                    ProjectRenameTask.stage.in_(
                                        (
                                            "prepared",
                                            "directory_moved",
                                            "committed",
                                            "blocked",
                                        )
                                    ),
                                )
                            )
                        ).all()
                    )
                    if any(
                        candidate_row.directory_name
                        in {item.target_directory, item.temporary_directory}
                        for item in other_tasks
                    ):
                        raise ProjectRenameBlocked
                    task = ProjectRenameTask(
                        id=str(uuid4()),
                        workspace_id=workspace.id,
                        project_id=normalized_id,
                        request_id=request_id,
                        operation="reassociate",
                        candidate_id=normalized_candidate,
                        source_name=project_row.name,
                        target_name=project_row.name,
                        source_directory=project_row.directory_name or "",
                        source_memory_project_id=external,
                        target_directory=candidate_row.directory_name,
                        temporary_directory=None,
                        move_directory=False,
                        expected_revision=expected_version,
                        applied_revision=expected_version + 1,
                        stage="committed",
                        manifest=manifest,
                        updated_at=now,
                    )
                    session.add(task)
                    project_row.directory_name = candidate_row.directory_name
                    project_row.directory_key = target_key
                    project_row.root_path = str(target_path)
                    project_row.memory_project_id = None
                    project_row.revision = expected_version + 1
                    candidate_row.consumed_at = now
                    evidence_row.directory_name = candidate_row.directory_name
                    evidence_row.quarantined_at = None
                    evidence_row.quarantine_reason = None
                    evidence_row.pending_checkpoint_at = None
                    evidence_row.updated_at = now
                    session.add(
                        AuditEvent(
                            workspace_id=workspace.id,
                            actor_id=workspace.owner_id,
                            actor_type="user",
                            project_id=project_row.id,
                            action="project.reassociate",
                            result="success",
                        )
                    )
                    await session.flush()
                    await session.refresh(project_row)
                    task.result = self._snapshot_project(project_row)
                    if not await self._move_intact(workspace, task):
                        await session.rollback()
                        raise ProjectRenameBlocked
                    await self._commit(session, workspace)
            if not await self._finish_committed_task(
                workspace, task, restart=was_running
            ):
                raise ProjectRegistryUnavailable
            return await self.get_active(workspace, normalized_id)

    @staticmethod
    def _snapshot_project(project: Project) -> str:
        created_at = project.created_at
        return json.dumps(
            {
                "id": project.id,
                "workspace_id": project.workspace_id,
                "name": project.name,
                "memory_project_name": project.memory_project_name,
                "root_path": project.root_path,
                "directory_name": project.directory_name,
                "directory_key": project.directory_key,
                "memory_project_id": project.memory_project_id,
                "is_default": project.is_default,
                "visibility": project.visibility,
                "state": project.state,
                "owner_agent_id": project.owner_agent_id,
                "request_id": project.request_id,
                "permission_version": project.permission_version,
                "revision": project.revision,
                "created_at": created_at.isoformat() if created_at else None,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _detached_project(task: ProjectRenameTask) -> Project:
        if not task.result:
            raise ProjectRenameBlocked
        data = json.loads(task.result)
        created_at = data.pop("created_at", None)
        project = Project(**data)
        if isinstance(created_at, str):
            project.created_at = datetime.fromisoformat(created_at)
        return project

    @staticmethod
    def _target_name(project: Project, raw_name: str) -> tuple[str, str | None]:
        if project.visibility == "agent_private":
            raw = raw_name
            if raw.startswith(AGENT_PREFIX):
                raw = raw[len(AGENT_PREFIX) :]
            agent_name = validate_agent_name(raw)
            return agent_project_name(agent_name), agent_name
        return validate_project_name(raw_name), None

    async def _pending_task_for_project(
        self, workspace: Workspace, project_id: str
    ) -> ProjectRenameTask | None:
        async with self._sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask)
                .where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.project_id == str(project_id),
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .order_by(ProjectRenameTask.created_at.desc())
                .limit(1)
            )

    async def _task_for_request(
        self, workspace: Workspace, request_id: str
    ) -> ProjectRenameTask | None:
        async with self._sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.request_id == request_id,
                )
            )

    async def _ensure_target_available(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        target_directory: str,
        *,
        move_directory: bool,
    ) -> None:
        target_name_key = directory_key(target_name)
        target_directory_key = directory_key(target_directory)
        for item in await self._all_for_workspace(workspace):
            if item.id == project.id:
                continue
            if directory_key(item.name) == target_name_key:
                raise ProjectTargetOccupied
            if move_directory and item.directory_key == target_directory_key:
                raise ProjectTargetOccupied

    @staticmethod
    def _temporary_name(storage: UserStorage, source: str, target: str) -> str:
        for _ in range(8):
            candidate = f"memora-rename-{uuid4().hex}"
            if candidate in {source, target}:
                continue
            if not project_directory_occupied(storage, candidate, ignore=source):
                return candidate
        raise ProjectRenameBlocked

    async def _recover_task_locked(self, workspace: Workspace, task_id: str) -> None:
        async with self._sessions() as session:
            task = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task_id,
                )
            )
            if task is None:
                return
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == task.project_id,
                )
            )
            if project is None:
                return
            if task.stage in {"completed", "rolled_back", "blocked"}:
                return
            stage = task.stage
            move_directory = bool(task.move_directory)
            source_name = task.source_name
            target_name = task.target_name
            source_directory = task.source_directory
            target_directory = task.target_directory
            temporary_directory = task.temporary_directory
            expected_revision = task.expected_revision
            applied_revision = task.applied_revision
            manifest = task.manifest
            committed = (
                applied_revision is not None
                and project.revision == applied_revision
                and project.name == target_name
                and project.directory_name == target_directory
            )
            uncommitted = (
                project.revision == expected_revision
                and project.name == source_name
                and project.directory_name == source_directory
            )
        if not move_directory:
            if task.operation == "reassociate":
                if committed:
                    if stage != "committed":
                        await self._set_task_stage(workspace, task_id, "blocked")
                        return
                    try:
                        await self._finish_committed_task(workspace, task)
                    except ProjectRenameBlocked:
                        return
                    return
                await self._set_task_stage(
                    workspace, task_id, "rolled_back" if uncommitted else "blocked"
                )
                return
            await self._set_task_stage(
                workspace, task_id, "rolled_back" if uncommitted else "blocked"
            )
            return
        if not committed and not uncommitted:
            await self._set_task_stage(workspace, task_id, "blocked")
            return
        if committed:
            if stage != "committed":
                await self._set_task_stage(workspace, task_id, "blocked")
                return
            try:
                await self._finish_committed_task(workspace, task)
            except ProjectRenameBlocked:
                # The project is quarantined. Recovery of other tasks continues.
                return
            return
        if stage not in {"prepared", "directory_moved"}:
            await self._set_task_stage(workspace, task_id, "blocked")
            return

        storage = self.user_storage(workspace)
        if not await self._move_intact(workspace, task, at_source=True):
            # Restore only the single proven copy, including an interrupted
            # first leg of a case-only move.
            if await self._move_intact(workspace, task):
                current = target_directory
            elif temporary_directory and await asyncio.to_thread(
                relocation_matches,
                storage,
                temporary_directory,
                source_directory,
                target_directory,
                manifest,
            ):
                current = temporary_directory
            else:
                await self._set_task_stage(workspace, task_id, "blocked")
                return
            try:
                restore_temp = None
                if directory_key(current) == directory_key(source_directory):
                    restore_temp = await asyncio.to_thread(
                        self._temporary_name, storage, current, source_directory
                    )
                await asyncio.to_thread(
                    rename_project_directory,
                    storage,
                    current,
                    source_directory,
                    temporary_name=restore_temp,
                )
            except (OSError, ValueError, ProjectRenameBlocked):
                await self._set_task_stage(workspace, task_id, "blocked")
                return
        await self._finish_rollback(workspace, task)

    async def _move_intact(
        self, workspace: Workspace, task: ProjectRenameTask, *, at_source: bool = False
    ) -> bool:
        storage = self.user_storage(workspace)
        if (
            task.operation == "reassociate"
            and not task.move_directory
            and not at_source
        ):
            manifest = await asyncio.to_thread(
                candidate_directory_manifest, storage, task.target_directory
            )
            return manifest is not None and manifest == task.manifest
        expected, other = task.target_directory, task.source_directory
        if at_source:
            expected, other = other, expected
        return await asyncio.to_thread(
            relocation_matches,
            self.user_storage(workspace),
            expected,
            other,
            task.temporary_directory,
            task.manifest,
        )

    async def _finish_rollback(
        self, workspace: Workspace, task: ProjectRenameTask
    ) -> bool:
        intact = await self._move_intact(workspace, task, at_source=True)
        await self._set_task_stage(
            workspace, task.id, "rolled_back" if intact else "blocked"
        )
        if not intact:
            await self._publish(workspace)
        return intact

    async def _block_move(self, workspace: Workspace, task_id: str) -> None:
        await self._set_task_stage(workspace, task_id, "blocked")
        await self._publish(workspace)
        raise ProjectRenameBlocked

    async def _set_task_stage(
        self, workspace: Workspace, task_id: str, stage: str
    ) -> None:
        async with self._sessions() as session:
            task = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task_id,
                )
            )
            if task is None:
                return
            task.stage = stage
            task.updated_at = datetime.now(UTC)
            await session.commit()

    async def _finish_committed_task(
        self, workspace: Workspace, task: ProjectRenameTask, *, restart: bool = False
    ) -> bool:
        """Finish the initial request and interrupted registrations identically."""
        async with self._sessions() as session:
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == task.project_id,
                    Project.state == "active",
                    Project.revision == task.applied_revision,
                    Project.name == task.target_name,
                    Project.directory_name == task.target_directory,
                )
            )
        if (
            project is None
            or (
                task.source_memory_project_id
                and project.memory_project_id
                and project.memory_project_id != task.source_memory_project_id
            )
            or (
                task.operation == "reassociate"
                and not await self._reassociate_intact(workspace, task)
            )
            or not await self._move_intact(workspace, task)
        ):
            await self._block_move(workspace, task.id)
        storage = self.storage(workspace)
        running = restart or self._active(workspace, storage)
        try:
            with self.publication_scope({task.project_id}):
                if running or task.source_memory_project_id:
                    if not await self._synchronize_locked(workspace, relocation=task):
                        return False
                elif not await self._publish(
                    workspace, include_project_ids={task.project_id}
                ):
                    return False
        except (
            ProjectRegistryUnavailable,
            ProjectStorageMissing,
            ProjectPathViolation,
            ValueError,
            OSError,
        ):
            # A failed HTTP call may already have updated BM. Preserve the
            # committed task and original UUID for idempotent reconciliation.
            return False
        finally:
            if (
                not running
                and task.source_memory_project_id
                and self._active(workspace, storage)
            ):
                # Only a previously registered idle project needs a temporary
                # process to update its existing upstream path.
                async with self._maintenance(workspace, storage):
                    pass

        async with self._sessions() as session:
            row = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task.id,
                    ProjectRenameTask.stage == "committed",
                )
            )
            if row is None:
                return False
            if not row.result:
                project = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == workspace.id,
                        Project.id == row.project_id,
                    )
                )
                if project is None:
                    return False
                row.result = self._snapshot_project(project)
            if not await self._move_intact(workspace, row) or (
                row.operation == "reassociate"
                and not await self._reassociate_intact(workspace, row)
            ):
                await session.rollback()
                await self._block_move(workspace, task.id)
            row.stage = "completed"
            row.updated_at = datetime.now(UTC)
            await session.commit()
        return True

    async def rename(
        self,
        workspace: Workspace,
        project_id: str,
        raw_name: str,
        *,
        move_directory: bool,
        expected_version: int,
        request_id: str,
    ) -> Project:
        try:
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError) as error:
            raise ProjectNotFound from error
        async with (
            self.coordinate(),
            self.lock(workspace),
            self.project_gate(normalized_id),
        ):
            project = await self.get_active(workspace, normalized_id)
            if project.revision != expected_version:
                # A duplicate completed request still returns its original result.
                existing_for_version = await self._task_for_request(
                    workspace, request_id
                )
                if existing_for_version is None:
                    raise ProjectVersionConflict
            target_name, agent_name = self._target_name(project, raw_name)
            target_directory = target_name
            pending_for_project = await self._pending_task_for_project(
                workspace, normalized_id
            )
            if (
                pending_for_project is not None
                and pending_for_project.request_id != request_id
            ):
                raise ProjectRenameBlocked
            existing = await self._task_for_request(workspace, request_id)
            if existing is not None:
                if (
                    existing.project_id != project.id
                    or existing.target_name != target_name
                    or bool(existing.move_directory) != bool(move_directory)
                ):
                    raise ProjectVersionConflict
                # A still-recoverable task only replays with its original
                # revision; a finished or stopped task accepts the project's
                # current revision so the registration can be retried.
                if (
                    existing.stage not in {"completed", "committed", "blocked"}
                    and existing.expected_revision != expected_version
                ):
                    raise ProjectVersionConflict
                if existing.stage == "completed":
                    # A completed relocation is a terminal snapshot: later
                    # normal note changes must not break idempotent replay.
                    return self._detached_project(existing)
                if existing.stage == "blocked":
                    raise ProjectRenameBlocked
                if existing.stage == "committed":
                    if not await self._finish_committed_task(workspace, existing):
                        raise ProjectRegistryUnavailable
                    refreshed = await self._task_for_request(workspace, request_id)
                    if refreshed is None:
                        raise ProjectRenameBlocked
                    return self._detached_project(refreshed)
                await self._recover_task_locked(workspace, existing.id)
                existing = await self._task_for_request(workspace, request_id)
                if existing is None:
                    raise ProjectRenameBlocked
                if existing.stage == "completed":
                    return self._detached_project(existing)
                if existing.stage == "blocked":
                    raise ProjectRenameBlocked
                if existing.stage != "rolled_back":
                    raise ProjectRenameBlocked
                project = await self.get_active(workspace, normalized_id)
                if project.revision != expected_version:
                    raise ProjectVersionConflict
            elif project.revision != expected_version:
                raise ProjectVersionConflict

            await self._ensure_target_available(
                workspace,
                project,
                target_name,
                target_directory,
                move_directory=move_directory,
            )
            if not move_directory or target_directory == project.directory_name:
                return await self._rename_display(
                    workspace,
                    project,
                    target_name,
                    agent_name,
                    expected_version,
                    request_id,
                    existing,
                    move_directory=move_directory,
                )
            return await self._rename_with_directory(
                workspace,
                project,
                target_name,
                target_directory,
                agent_name,
                expected_version,
                request_id,
                existing,
            )

    async def _rename_display(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        agent_name: str | None,
        expected_version: int,
        request_id: str,
        existing: ProjectRenameTask | None,
        *,
        move_directory: bool = False,
    ) -> Project:
        task_id = existing.id if existing else str(uuid4())
        async with self._sessions() as session:
            project_row = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == project.id,
                )
            )
            if project_row is None or project_row.revision != expected_version:
                raise ProjectVersionConflict
            task = (
                await session.scalar(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.id == task_id,
                    )
                )
                if existing is not None
                else None
            )
            if task is None:
                task = ProjectRenameTask(
                    id=task_id,
                    workspace_id=workspace.id,
                    project_id=project.id,
                    request_id=request_id,
                    operation="rename",
                    candidate_id=None,
                )
                session.add(task)
            task.operation = "rename"
            task.candidate_id = None
            task.source_name = project_row.name
            task.target_name = target_name
            task.source_directory = project_row.directory_name or ""
            task.target_directory = project_row.directory_name or ""
            task.temporary_directory = None
            task.move_directory = move_directory
            task.expected_revision = expected_version
            task.applied_revision = expected_version + 1
            task.stage = "completed"
            task.manifest = None
            task.result = None
            task.updated_at = datetime.now(UTC)
            project_row.name = target_name
            project_row.revision = expected_version + 1
            if agent_name and project_row.owner_agent_id:
                agent = await session.get(Agent, project_row.owner_agent_id)
                if agent is None:
                    raise ProjectRenameBlocked
                agent.name = agent_name
            session.add(
                AuditEvent(
                    workspace_id=workspace.id,
                    actor_id=workspace.owner_id,
                    actor_type="user",
                    project_id=project_row.id,
                    action="project.rename",
                    result="success",
                )
            )
            await session.flush()
            await session.refresh(project_row)
            task.result = self._snapshot_project(project_row)
            await session.commit()
        return await self.get_active(workspace, project.id)

    async def _source_binding(
        self, workspace: Workspace, project: Project, source: Path
    ) -> str | None:
        """Never use a client-supplied or stale upstream UUID for a path change."""
        rows = await self._registry_rows(workspace, self.storage(workspace))
        if rows is None:
            if project.memory_project_id:
                raise ProjectRegistryUnavailable
            return None
        matches = [external for _, external, path in rows if Path(path) == source]
        if not matches and not project.memory_project_id:
            return None
        if len(matches) != 1 or matches[0] != project.memory_project_id:
            # An auto-registered project needs ordinary sync to confirm the
            # platform binding before it can be moved.
            raise ProjectRegistryUnavailable
        try:
            external = str(UUID(matches[0]))
        except (TypeError, ValueError, AttributeError) as error:
            raise ProjectRegistryUnavailable from error
        if sum(row[1] == external for row in rows) != 1:
            raise ProjectRegistryUnavailable
        return external

    async def _update_binding(
        self, workspace: Workspace, task: ProjectRenameTask, url: object
    ) -> None:
        """Only patch the saved binding at its proven source or destination."""
        storage = self.user_storage(workspace)
        source = storage.project_root(task.source_directory)
        target = storage.project_root(task.target_directory)
        external = task.source_memory_project_id
        rows = await self._registry_rows(workspace, self.storage(workspace))
        if not external or rows is None:
            raise ProjectRegistryUnavailable
        paths = [Path(raw) for _, eid, raw in rows if eid == external]
        if (
            len(paths) != 1
            or paths[0] not in {source, target}
            or any(
                Path(raw) in {source, target} and eid != external
                for _, eid, raw in rows
            )
        ):
            raise ProjectRegistryUnavailable
        # On Windows Path equality alone cannot distinguish a case-only move.
        if paths[0].name != target.name:
            await self._relocate_upstream(workspace, external, target)

    async def _rename_with_directory(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        target_directory: str,
        agent_name: str | None,
        expected_version: int,
        request_id: str,
        existing: ProjectRenameTask | None,
    ) -> Project:
        storage = self.user_storage(workspace)
        runtime_storage = self.storage(workspace)
        source_root = await self.project_root(workspace, project)
        try:
            manifest = await asyncio.to_thread(directory_manifest, source_root)
        except (ValueError, OSError) as error:
            raise ProjectRenameBlocked from error
        external = await self._source_binding(workspace, project, source_root)
        try:
            occupied = await asyncio.to_thread(
                project_directory_occupied,
                storage,
                target_directory,
                ignore=project.directory_name,
            )
        except StorageConflict as error:
            raise ProjectTargetOccupied from error
        except StoragePathViolation as error:
            raise ProjectPathViolation from error
        if occupied:
            raise ProjectTargetOccupied
        case_only = target_directory != project.directory_name and directory_key(
            target_directory
        ) == directory_key(project.directory_name)
        temporary_name = (
            await asyncio.to_thread(
                self._temporary_name,
                storage,
                str(project.directory_name),
                target_directory,
            )
            if case_only
            else None
        )
        task_id = existing.id if existing else str(uuid4())
        was_running = self._active(workspace, runtime_storage)
        target_path = storage.project_root(target_directory)
        async with AsyncExitStack() as stack:
            # The maintenance mutex is held even when the engine is idle so a
            # concurrent start or shared-engine restart cannot spawn a runtime
            # on top of the moving directory.
            try:
                await stack.enter_async_context(
                    self._maintenance(workspace, runtime_storage)
                )
            except RuntimeError as error:
                raise ProjectRenameBlocked from error
            async with self._sessions() as session:
                task = (
                    await session.scalar(
                        select(ProjectRenameTask).where(
                            ProjectRenameTask.workspace_id == workspace.id,
                            ProjectRenameTask.id == task_id,
                        )
                    )
                    if existing is not None
                    else None
                )
                if task is None:
                    task = ProjectRenameTask(
                        id=task_id,
                        workspace_id=workspace.id,
                        project_id=project.id,
                        request_id=request_id,
                        operation="rename",
                        candidate_id=None,
                    )
                    session.add(task)
                task.operation = "rename"
                task.candidate_id = None
                task.source_name = project.name
                task.target_name = target_name
                task.source_directory = str(project.directory_name)
                task.source_memory_project_id = external
                task.target_directory = target_directory
                task.temporary_directory = temporary_name
                task.move_directory = True
                task.expected_revision = expected_version
                task.applied_revision = None
                task.stage = "prepared"
                task.manifest = manifest
                task.result = None
                task.updated_at = datetime.now(UTC)
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == workspace.id)
                    .values(sync_pending=True)
                )
                await session.commit()
            try:
                await asyncio.to_thread(
                    rename_project_directory,
                    storage,
                    str(project.directory_name),
                    target_directory,
                    temporary_name=temporary_name,
                )
            except StorageCapabilityUnavailable as error:
                if not await self._finish_rollback(workspace, task):
                    raise ProjectRenameBlocked from error
                raise ProjectRenameUnsupported from error
            except (ValueError, OSError) as error:
                await self._set_task_stage(workspace, task_id, "blocked")
                await self._publish(workspace)
                if isinstance(error, StorageConflict):
                    raise ProjectTargetOccupied from error
                raise ProjectRenameBlocked from error
            await self._set_task_stage(workspace, task_id, "directory_moved")
            async with self._sessions() as session:
                project_row = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == workspace.id,
                        Project.id == project.id,
                    )
                )
                if project_row is None or project_row.revision != expected_version:
                    raise ProjectVersionConflict
                task_row = await session.scalar(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.id == task_id,
                    )
                )
                if task_row is None:
                    raise ProjectRenameBlocked
                project_row.name = target_name
                project_row.directory_name = target_directory
                project_row.directory_key = directory_key(target_directory)
                project_row.root_path = str(target_path)
                project_row.memory_project_id = None
                project_row.revision = expected_version + 1
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == workspace.id,
                        ProjectOwnershipEvidence.project_id == project.id,
                    )
                )
                if evidence is not None:
                    evidence.directory_name = target_directory
                    evidence.updated_at = datetime.now(UTC)
                if agent_name and project_row.owner_agent_id:
                    agent = await session.get(Agent, project_row.owner_agent_id)
                    if agent is None:
                        raise ProjectRenameBlocked
                    agent.name = agent_name
                task_row.stage = "committed"
                task_row.applied_revision = expected_version + 1
                task_row.updated_at = datetime.now(UTC)
                session.add(
                    AuditEvent(
                        workspace_id=workspace.id,
                        actor_id=workspace.owner_id,
                        actor_type="user",
                        project_id=project_row.id,
                        action="project.rename",
                        result="success",
                    )
                )
                await session.flush()
                await session.refresh(project_row)
                task_row.result = self._snapshot_project(project_row)
                # Last check inside the transaction, after directory_moved and
                # the staged Project, Agent and audit changes. Roll them all
                # back before writing the durable blocked state separately.
                if not await self._move_intact(workspace, task_row):
                    await session.rollback()
                    await self._block_move(workspace, task_id)
                await self._commit(session, workspace)
        if not await self._finish_committed_task(
            workspace, task_row, restart=was_running
        ):
            raise ProjectRegistryUnavailable
        return await self.get_active(workspace, project.id)

    async def set_default(self, workspace: Workspace, project_id: str) -> Project:
        async with self.coordinate(), self.lock(workspace):
            project = await self.get_active(workspace, project_id)
            if await self.rename_task_pending(project.id):
                raise ProjectRenameBlocked
            await self.project_root(workspace, project)
            async with self._sessions() as session:
                await session.execute(
                    Project.__table__.update()
                    .where(Project.workspace_id == workspace.id)
                    .values(is_default=False)
                )
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(is_default=True)
                )
                await self._commit(session, workspace)
            await self._publish(workspace)
            return await self.get_active(workspace, project.id)

    async def delete(self, workspace: Workspace, project_id: str) -> None:
        async with self.coordinate(), self.lock(workspace):
            project = await self.get_active(workspace, project_id)
            if project.owner_agent_id:
                async with self._sessions() as session:
                    status = await session.scalar(
                        select(Agent.status).where(
                            Agent.workspace_id == workspace.id,
                            Agent.id == project.owner_agent_id,
                        )
                    )
                if status != "disabled":
                    raise AgentActive
            if project.is_default:
                raise DefaultProjectConflict
            async with self._sessions() as session:
                if project.visibility == "workspace_shared":
                    await session.execute(
                        update(ProjectAgentGrant)
                        .where(
                            ProjectAgentGrant.workspace_id == workspace.id,
                            ProjectAgentGrant.project_id == project.id,
                            ProjectAgentGrant.revoked_at.is_(None),
                        )
                        .values(revoked_at=func.now())
                    )
                    session.add(
                        AuditEvent(
                            workspace_id=workspace.id,
                            actor_id=workspace.owner_id,
                            actor_type="user",
                            project_id=project.id,
                            action="unshare",
                            result="success",
                        )
                    )
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(
                        permission_version=Project.permission_version + 1,
                        state="deleted",
                        memory_project_id=None,
                    )
                )
                await self._commit(session, workspace)
            await self._publish(workspace)

    async def restore(self, workspace: Workspace, project_id: str) -> Project:
        async with self.coordinate(), self.lock(workspace):
            try:
                normalized_id = str(UUID(project_id))
            except (ValueError, TypeError) as error:
                raise ProjectNotFound from error
            async with self._sessions() as session:
                project = await session.scalar(
                    select(Project).where(
                        Project.id == normalized_id,
                        Project.workspace_id == workspace.id,
                        Project.state == "deleted",
                    )
                )
                if project is None:
                    raise ProjectNotFound
                root = await self.project_root(workspace, project)
                if not await asyncio.to_thread(root.is_dir):
                    raise ProjectStorageMissing
                if os.name != "nt":
                    await asyncio.to_thread(root.chmod, 0o700)
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == normalized_id,
                        Project.workspace_id == workspace.id,
                        Project.state == "deleted",
                    )
                    .values(state="active", memory_project_id=None)
                )
                await self._commit(session, workspace)
            await self._publish(workspace)
            return await self.get_active(workspace, normalized_id)

    async def runtime_url(self, workspace: Workspace) -> str:
        scope = self._scope(workspace)
        status = await self.engine.runtime.ensure_ready(scope)
        url = self.engine.runtime.running_url(scope)
        if not status.running or not isinstance(url, str):
            raise ProjectRegistryUnavailable
        return url

    async def resolve_memory_id(
        self, workspace: Workspace, project: Project
    ) -> str | None:
        root = await self.project_root(workspace, project)
        bindings = await self.engine.registry.resolve_bindings(
            self._scope(workspace), {root}
        )
        binding = bindings.get(root)
        return binding.external_id if binding is not None else None

    async def project_root(self, workspace: Workspace, project: Project) -> Path:
        root = await asyncio.to_thread(self._validate_project_root, workspace, project)
        if self._sessions is not None:
            await self._verify_root_identity(workspace, project, root)
        return root

    async def _verify_root_identity(
        self, workspace: Workspace, project: Project, root: Path
    ) -> None:
        """Never trust a directory at the registered path without its identity."""
        async with self._sessions() as session:
            evidence = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == workspace.id,
                    ProjectOwnershipEvidence.project_id == project.id,
                )
            )
        if evidence is None:
            return
        if evidence.quarantined_at is not None:
            raise ProjectQuarantined
        expected = manifest_root_identity(evidence.manifest)
        if expected is None:
            return
        actual = await asyncio.to_thread(directory_root_identity, root)
        if actual is None:
            raise ProjectStorageMissing
        if actual == expected:
            return
        now = datetime.now(UTC)
        async with self._sessions() as session:
            row = await session.scalar(
                select(ProjectOwnershipEvidence).where(
                    ProjectOwnershipEvidence.workspace_id == workspace.id,
                    ProjectOwnershipEvidence.project_id == project.id,
                )
            )
            if row is not None and row.quarantined_at is None:
                row.quarantined_at = now
                row.quarantine_reason = "directory_replaced"
                row.updated_at = now
                await session.commit()
        raise ProjectQuarantined

    def _validate_project_root(self, workspace: Workspace, project: Project) -> Path:
        """Derive the only permitted business root from persisted directory fields."""
        directory_name = getattr(project, "directory_name", None)
        key = getattr(project, "directory_key", None)
        if not directory_name or not key:
            raise ProjectPathViolation
        try:
            return resolve_project_root(
                self.user_storage(workspace),
                project_id=project.id,
                directory_name=directory_name,
                directory_key=key,
                root_path=project.root_path,
            )
        except ProjectDirectoryMissing as error:
            raise ProjectStorageMissing from error
        except StoragePathViolation as error:
            raise ProjectPathViolation from error

    async def _all_for_workspace(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                (
                    await session.scalars(
                        select(Project)
                        .where(Project.workspace_id == workspace.id)
                        .order_by(Project.created_at, Project.id)
                    )
                ).all()
            )

    async def report_unmanaged(self) -> None:
        """Surface crash-leftover directories without claiming or deleting them."""
        for workspace in await self.maintenance_workspaces():
            storage = self.user_storage(workspace)
            if not await asyncio.to_thread(storage.project_root_dir.exists):
                continue
            records = await self._all_for_workspace(workspace)
            registered = {
                item.directory_name for item in records if item.directory_name
            }
            try:
                orphans = await asyncio.to_thread(
                    unmanaged_project_directories, storage, registered
                )
            except (OSError, StoragePathViolation):
                logger.warning("无法检查工作区 %s 的项目目录", workspace.id)
                continue
            if orphans:
                logger.warning(
                    "工作区 %s 存在未登记的项目目录：%s",
                    workspace.id,
                    "、".join(orphans),
                )

    async def rename_task_pending(self, project_id: str) -> bool:
        """Whether this Project is frozen by an unresolved relocation task."""
        async with self._sessions() as session:
            found = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.project_id == str(project_id),
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
        return found is not None

    async def recoverable_tasks_for_workspace(
        self, workspace: Workspace
    ) -> dict[str, ProjectRenameTask]:
        """Latest unresolved relocation task for each Project in a workspace."""
        if self._sessions is None:
            return {}
        async with self._sessions() as session:
            tasks = list(
                await session.scalars(
                    select(ProjectRenameTask)
                    .where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                    .order_by(
                        ProjectRenameTask.created_at.desc(),
                        ProjectRenameTask.id.desc(),
                    )
                )
            )
        latest: dict[str, ProjectRenameTask] = {}
        for task in tasks:
            latest.setdefault(task.project_id, task)
        return latest

    async def _unresolved_project_ids(self, workspace_ids: set[str]) -> set[str]:
        """Projects with a durable relocation task still awaiting resolution."""
        if not workspace_ids or self._sessions is None:
            return set()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ProjectRenameTask.project_id).where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                )
            ).all()
        return {row[0] for row in rows}

    async def _recoverable_unresolved_project_ids(
        self, workspace_ids: set[str]
    ) -> set[str]:
        """Projects whose relocation is still auto-recoverable (``blocked`` excluded).

        A ``blocked`` task can only be cleared by manual intervention, so it must
        not keep a workspace reported as unsynced nor leave the durable
        ``sync_pending`` flag set forever. The blocked project still stays out of
        publication through :meth:`_unresolved_project_ids` (see ADR-0014), so its
        upstream entry and UUID are preserved without stalling healthy peers.
        """
        if not workspace_ids or self._sessions is None:
            return set()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ProjectRenameTask.project_id).where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed")
                        ),
                    )
                )
            ).all()
        return {row[0] for row in rows}

    async def _pending_tasks(self, workspace_ids: set[str]) -> list[ProjectRenameTask]:
        """All unresolved relocation tasks for the workspaces being published."""
        if not workspace_ids or self._sessions is None:
            return []
        async with self._sessions() as session:
            return list(
                await session.scalars(
                    select(ProjectRenameTask)
                    .where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                    .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
                )
            )

    async def has_pending_relocation_bindings(self, storage: object) -> bool:
        """Whether a still-recoverable task protects an upstream UUID at startup.

        A ``blocked`` task can never be auto-recovered: it needs manual
        intervention. Treating it as a startup gate would keep the shared engine
        paused forever, so every unrelated project behind that engine would lose
        indexing and registration. A blocked project's own upstream entry is still
        preserved by ordinary publication, so excluding it here keeps its UUID
        intact without stalling other projects (see ADR-0014).
        """
        if self._sessions is None:
            return False
        from memora.infrastructure.project_storage import (
            SharedEngineStorage,
            UserStorage,
        )

        if isinstance(storage, SharedEngineStorage):
            workspace_ids = {ws.id for ws in await self.maintenance_workspaces()}
        elif isinstance(storage, UserStorage):
            workspace_ids = {
                ws.id
                for ws in await self.maintenance_workspaces()
                if self.user_storage(ws) == storage
            }
        else:
            return False
        if not workspace_ids:
            return False
        async with self._sessions() as session:
            found = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id.in_(workspace_ids),
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed")
                    ),
                    ProjectRenameTask.source_memory_project_id.is_not(None),
                    ProjectRenameTask.source_memory_project_id != "",
                )
                .limit(1)
            )
        return found is not None

    async def _project_id_for_registered_key(self, key: str) -> str | None:
        """Resolve a registered path key to its platform project ID for logging."""
        if self._sessions is None:
            return None
        try:
            async with self._sessions() as session:
                for project_id, root_path in (
                    await session.execute(select(Project.id, Project.root_path))
                ).all():
                    if not root_path:
                        continue
                    try:
                        if registry_key(str(root_path)) == key:
                            return str(project_id)
                    except (OSError, RuntimeError, ValueError):
                        continue
                tasks = (
                    await session.execute(
                        select(
                            ProjectRenameTask.project_id,
                            ProjectRenameTask.source_directory,
                            ProjectRenameTask.target_directory,
                            Workspace,
                        ).join(
                            Workspace,
                            Workspace.id == ProjectRenameTask.workspace_id,
                        )
                    )
                ).all()
                for project_id, source_dir, target_dir, workspace in tasks:
                    storage = self.user_storage(workspace)
                    for name in (source_dir, target_dir):
                        if not name:
                            continue
                        try:
                            candidate = str(storage.project_root(name))
                            if registry_key(candidate) == key:
                                return str(project_id)
                        except (OSError, RuntimeError, ValueError):
                            continue
        except SQLAlchemyError:
            return None
        return None

    async def engine_start_safe(
        self,
        storage: object,
        workspace: Workspace | None = None,
        *,
        shared: bool = False,
    ) -> bool:
        """Whether an engine process may start without recreating a directory.

        Basic Memory recreates a missing registered project directory on start,
        which would clobber a project whose external rename is still awaiting
        offline reassociation. Publication may keep the old entry to preserve
        its upstream UUID, but the process must not spawn while any registered
        project path is missing or a symlink. Recovery is an offline maintenance
        flow (reassociate) -- the engine never legitimately starts over a gap.

        The shared engine's own synthetic ``main_root`` is not a platform
        project: Basic Memory creates and owns it, so a missing ``main`` entry
        must not block the start.
        """
        main_root = getattr(storage, "main_root", None)
        try:
            main_key = registry_key(str(main_root)) if main_root is not None else None
        except (OSError, RuntimeError):
            main_key = None
        entries = await self._registered_entries(workspace, storage, shared=shared)
        for key, (_, raw_path) in entries.items():
            if main_key is not None and key == main_key:
                # Basic Memory's own empty main project; it is recreated by the
                # engine itself and carries no platform data to lose.
                continue
            path = Path(raw_path)
            try:
                is_link, exists = await asyncio.to_thread(
                    lambda p=path: (p.is_symlink(), p.exists())
                )
            except OSError:
                return False
            if is_link or not exists:
                reason = "symlink" if is_link else "missing"
                project_id = await self._project_id_for_registered_key(key)
                if project_id:
                    logger.warning(
                        "项目 %s 登记目录不可用（%s），暂不启动引擎",
                        project_id,
                        reason,
                    )
                else:
                    logger.warning("登记目录不可用（%s），暂不启动引擎", reason)
                return False
        return True

    async def _preserved_entry(
        self,
        workspace: Workspace,
        project: Project,
        raw_entries: dict[str, tuple[str, str]],
        tasks: Sequence[ProjectRenameTask],
    ) -> tuple[str, _PreservedProjectEntry | None]:
        """Keep an omitted project's existing engine entry without retrusting it."""
        storage = self.user_storage(workspace)
        candidates: list[str] = []
        if getattr(project, "root_path", None):
            candidates.append(str(project.root_path))
        directory_name = getattr(project, "directory_name", None)
        if directory_name:
            with contextlib.suppress(OSError, ValueError):
                candidates.append(str(storage.project_root(directory_name)))
        for task in tasks:
            if task.workspace_id != workspace.id or task.project_id != project.id:
                continue
            for name in (task.source_directory, task.target_directory):
                if not name:
                    continue
                try:
                    candidates.append(str(storage.project_root(name)))
                except (OSError, ValueError):
                    continue
        for candidate in candidates:
            try:
                found = raw_entries.get(registry_key(candidate))
            except (OSError, RuntimeError):
                continue
            if found is None:
                continue
            name, raw_path = found
            if not await self._preserved_path_safe(workspace, project, raw_path):
                return "unsafe", None
            return (
                "safe",
                _PreservedProjectEntry(
                    id=project.id,
                    state=project.state,
                    memory_project_name=name,
                    root_path=raw_path,
                    is_default=project.is_default,
                ),
            )
        return "none", None

    async def _preserved_path_safe(
        self, workspace: Workspace, project: Project, raw_path: str
    ) -> bool:
        """An omitted entry may be kept only at its recorded path, never a replacement."""
        storage = self.user_storage(workspace)
        path = Path(raw_path)
        try:
            parent_matches = os.path.normcase(str(path.parent)) == os.path.normcase(
                str(storage.project_root_dir)
            )
        except (OSError, ValueError):
            return False
        if not parent_matches:
            return False
        try:
            is_link, exists = await asyncio.to_thread(
                lambda: (path.is_symlink(), path.exists())
            )
        except OSError:
            return False
        if is_link:
            return False
        if not exists:
            # The original directory is missing. Keeping the existing entry is
            # what preserves the upstream UUID while recovery is pending.
            return True
        evidence = None
        if self._sessions is not None:
            async with self._sessions() as session:
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == workspace.id,
                        ProjectOwnershipEvidence.project_id == project.id,
                    )
                )
        if evidence is None or evidence.quarantined_at is not None:
            return False
        expected = manifest_root_identity(evidence.manifest)
        actual = await asyncio.to_thread(directory_root_identity, path)
        return expected is not None and actual == expected

    async def _publish(
        self, workspace: Workspace, *, include_project_ids: set[str] | None = None
    ) -> bool:
        """Publish one workspace's authorized projects. Failures stay retryable."""
        if not shared_engine():
            return await self._publish_all(
                [workspace], shared=False, include_project_ids=include_project_ids
            )
        # The shared engine serves every owner, so its map is rebuilt from all
        # workspaces instead of dropping the other users' projects.
        return await self._publish_all(
            await self.maintenance_workspaces(),
            shared=True,
            include_project_ids=include_project_ids,
        )

    async def _publish_all(
        self,
        workspaces: Sequence[Workspace],
        *,
        shared: bool,
        reset: bool = False,
        include_project_ids: set[str] | None = None,
    ) -> bool:
        """Publish an authorized project map, skipping unusable directories.

        Unresolved projects and unbound missing directories are left out of
        the engine map. If a bound or registered directory is gone or escapes
        its workspace, publication is refused and the workspace stays pending
        instead of silently removing its binding. Missing directories are
        never recreated.
        """
        if not shared and len(workspaces) != 1:
            # One user's configuration must never receive another user's
            # projects, so an independent publication is always per workspace.
            logger.error("独立模式拒绝一次发布多个工作区的项目配置")
            return False
        storage = (
            SharedEngineStorage.for_root(self._data_root)
            if shared
            else self.user_storage(workspaces[0])
        )
        try:
            records = [
                (owner, item)
                for owner in workspaces
                for item in await self._all_for_workspace(owner)
            ]
            unresolved: set[str] = await self._unresolved_project_ids(
                {owner.id for owner in workspaces}
            )
            include = include_project_ids or set()
            publication_owner = None if shared or not workspaces else workspaces[0]
            registered_keys = await self._registered_path_keys(
                publication_owner, storage, shared=shared
            )
            disabled_agents: set[str] = set()
            if self._sessions is not None:
                async with self._sessions() as session:
                    disabled_agents = set(
                        (
                            await session.scalars(
                                select(Agent.id).where(
                                    Agent.workspace_id.in_(
                                        {owner.id for owner in workspaces}
                                    ),
                                    Agent.status != "active",
                                )
                            )
                        ).all()
                    )
            usable: list[Project] = []
            unusable: list[tuple[Workspace, Project]] = []
            coordinated = bool(include)
            pending_tasks = await self._pending_tasks(
                {owner.id for owner in workspaces}
            )
            raw_entries = (
                await self._registered_entries(
                    publication_owner, storage, shared=shared
                )
                if coordinated or pending_tasks
                else {}
            )
            preserved: list[_PreservedProjectEntry] = []
            for owner, item in records:
                if item.state in {"active", "provisioning"}:
                    if item.id in unresolved - include:
                        # An unresolved relocation task must not expose a new
                        # directory, but an existing safe entry with an upstream
                        # UUID must be preserved so Basic Memory does not drop
                        # its original binding before recovery completes.
                        has_binding = any(
                            task.project_id == item.id and task.source_memory_project_id
                            for task in pending_tasks
                        )
                        if include or has_binding:
                            status, entry = await self._preserved_entry(
                                owner, item, raw_entries, pending_tasks
                            )
                            if status == "safe" and entry is not None:
                                preserved.append(entry)
                                unusable.append((owner, item))
                                continue
                            if status == "unsafe":
                                logger.error(
                                    "项目 %s 的原登记路径存在替换目录，拒绝改动引擎配置",
                                    item.id,
                                )
                                await self._mark_pending({owner.id})
                                return False
                        logger.warning(
                            "项目 %s 存在未决迁移任务，暂不登记到引擎", item.id
                        )
                        unusable.append((owner, item))
                        continue
                    try:
                        await self.project_root(owner, item)
                    except (ProjectPathViolation, ProjectStorageMissing) as error:
                        disabled_agent = (
                            getattr(item, "owner_agent_id", None) in disabled_agents
                        )
                        bound = (
                            bool(getattr(item, "memory_project_id", None))
                            or (
                                bool(item.root_path)
                                and registry_key(item.root_path) in registered_keys
                            )
                        ) and not disabled_agent
                        if bound:
                            if coordinated:
                                status, entry = await self._preserved_entry(
                                    owner, item, raw_entries, pending_tasks
                                )
                                if status == "safe" and entry is not None:
                                    preserved.append(entry)
                                    unusable.append((owner, item))
                                    continue
                            logger.error(
                                "项目 %s 的已绑定目录不可用，拒绝改动引擎配置：%s",
                                item.id,
                                error,
                            )
                            await self._mark_pending({owner.id})
                            return False
                        logger.warning(
                            "项目 %s 的目录不可用，暂不登记到引擎：%s", item.id, error
                        )
                        unusable.append((owner, item))
                        continue
                usable.append(item)
            scope = self._scope_for(publication_owner, storage, shared=shared)
            specs = [
                ProjectRegistrationSpec(
                    project_id=str(item.id),
                    engine_key=(
                        shared_name(str(item.id))
                        if shared
                        else item.memory_project_name
                    ),
                    root_path=Path(item.root_path),
                    is_default=bool(item.is_default),
                    state=item.state,
                )
                for item in [*usable, *preserved]
            ]
            try:
                await self.engine.registry.publish_projects(scope, specs, reset=reset)
            except (OSError, ValueError, EngineError):
                return False
            if unusable:
                # The remaining projects stay usable, but the durable flag keeps
                # the workspace retryable instead of looking fully synchronized.
                await self._mark_pending({owner.id for owner, _ in unusable})
        except (OSError, ValueError, EngineError):
            return False
        return True

    async def _mark_pending(self, workspace_ids: set[str]) -> None:
        """Record that a workspace still needs its registry synchronized."""
        if not workspace_ids:
            return
        async with self._sessions() as session:
            await session.execute(
                update(Workspace)
                .where(Workspace.id.in_(workspace_ids))
                .values(sync_pending=True)
            )
            await session.commit()

    async def _require_usable(
        self, workspace: Workspace, *, skip: set[str] | None = None
    ) -> None:
        """Refuse a synchronization that can not succeed yet.

        A registered directory that vanished is a recoverable state, not an
        engine failure: the workspace stays pending and the caller reports the
        missing directory explicitly.
        """
        for item in await self._all_for_workspace(workspace):
            if item.state in {"active", "provisioning"} and (
                not skip or item.id not in skip
            ):
                try:
                    await self.project_root(workspace, item)
                except ProjectQuarantined as error:
                    await self._mark_pending({workspace.id})
                    raise ProjectQuarantined from error
                except (ProjectStorageMissing, ProjectPathViolation) as error:
                    await self._mark_pending({workspace.id})
                    raise ProjectStorageMissing from error

    async def _verify_registry(
        self,
        workspace_or_storage: object,
        storage_or_resolved: object = None,
        resolved: dict[str, str] | None = None,
        *,
        deferred: dict[str, str] | None = None,
        shared: bool = False,
    ) -> None:
        """The engine registry must match the published projects exactly.

        A duplicated root, a missing registration or a row that points at a
        path the platform never published keeps the workspace pending instead
        of clearing it on a partial mapping. A skipped project with a durable
        relocation task may still be registered at its recorded source path
        under its original UUID until its own recovery pass updates it.
        """
        if resolved is None:
            workspace = None
            storage = workspace_or_storage
            resolved = (
                storage_or_resolved if isinstance(storage_or_resolved, dict) else {}
            )
        else:
            workspace = workspace_or_storage
            storage = storage_or_resolved
        rows = await self._registry_rows(workspace, storage, shared=shared)  # type: ignore[arg-type]
        if rows is None:
            raise ProjectRegistryUnavailable
        published: set[str] = set(
            await self._registered_entries(
                workspace,
                storage,
                shared=shared,  # type: ignore[arg-type]
            )
        )
        deferred = deferred or {}
        # The shared engine's own empty main is published without a platform
        # project, so it may be registered but is never required. Nothing else
        # outside the platform's own publication may appear.
        allowed = set(published) | set(deferred)
        seen: dict[str, str] = {}
        internals: set[int] = set()
        externals: set[str] = set()
        for internal, external, raw in rows:
            if not isinstance(raw, str) or type(internal) is not int or internal <= 0:
                raise ProjectRegistryUnavailable
            key = registry_key(raw)
            external_text = str(external)
            if (
                key not in allowed
                or (key not in published and deferred.get(key) != external_text)
                or key in seen
                or internal in internals
                or external_text in externals
            ):
                # Root, internal ID and external ID must all be unique: a
                # duplicated identity would route a request to another project.
                raise ProjectRegistryUnavailable
            seen[key] = external_text
            internals.add(internal)
            externals.add(external_text)
        # Every authorized project must be registered exactly once, and the
        # engine must not hold a row for a path the platform never published.
        if not set(resolved).issubset(seen):
            raise ProjectRegistryUnavailable
        if not set(seen).issubset(allowed):
            raise ProjectRegistryUnavailable
        for key, external in resolved.items():
            if seen.get(key) != external:
                raise ProjectRegistryUnavailable

    async def _pending_bindings(self, workspace: Workspace) -> list[ProjectRenameTask]:
        """Still-recoverable relocation tasks that may remove or reset bindings.

        ``blocked`` tasks are deliberately excluded: they are never auto-recovered,
        so letting one veto every other workspace's ordinary sync (or its own
        workspace's publication of unrelated projects) would strand healthy
        projects indefinitely. The blocked project itself stays isolated through
        the unresolved-project skip set inside ``_synchronize_locked`` and keeps
        its upstream entry preserved during publication.
        """
        query = (
            select(ProjectRenameTask)
            .where(
                ProjectRenameTask.stage.in_(
                    ("prepared", "directory_moved", "committed")
                )
            )
            .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
        )
        if not shared_engine():
            query = query.where(ProjectRenameTask.workspace_id == workspace.id)
        async with self._sessions() as session:
            return list(await session.scalars(query))

    async def synchronize(self, workspace: Workspace) -> bool:
        async with self.coordinate(), self.lock(workspace):
            pending = await self._pending_bindings(workspace)
            tasks = [task for task in pending if task.workspace_id == workspace.id]
            if not tasks:
                # Another owner's unfinished recovery is preserved through the
                # coordinated publication whenever this workspace has its own
                # task to finish. A bare general sync has no such include set, so
                # it must not rewrite the shared map while someone else is
                # mid-recovery -- defer just this pass instead of blocking their
                # task. Without another task the workspace syncs normally.
                if shared_engine() and any(
                    task.workspace_id != workspace.id for task in pending
                ):
                    return False
                return await self._synchronize_locked(workspace)
            completed = True
            for task in sorted(
                tasks, key=lambda item: (item.project_id, item.created_at, item.id)
            ):
                # Retry every project independently under its own gate so one
                # blocked task never hides another project's recovery.
                async with self.project_gate(task.project_id):
                    try:
                        if task.stage == "committed":
                            if not await self._finish_committed_task(workspace, task):
                                completed = False
                        else:
                            await self._recover_task_locked(workspace, task.id)
                    except ProjectRenameBlocked:
                        completed = False
            return completed and not await self._recoverable_unresolved_project_ids(
                {workspace.id}
            )

    async def _synchronize_locked(
        self, workspace: Workspace, *, relocation: ProjectRenameTask | None = None
    ) -> bool:
        pending = await self._unresolved_project_ids({workspace.id})
        include = {relocation.project_id} if relocation else set()
        skip = pending - include
        # Only recoverable unresolved work keeps the workspace "unsynced". A
        # blocked project is skipped for publication/isolation (``skip``) but is a
        # terminal state that never clears on its own, so it must not leave the
        # workspace pending forever or make this pass report failure.
        still_pending = (
            await self._recoverable_unresolved_project_ids({workspace.id}) - include
        )
        if relocation:
            # A missing directory for another project must not block independent
            # recovery. Quarantine and path violations still refuse publication.
            for item in await self._all_for_workspace(workspace):
                if (
                    item.state not in {"active", "provisioning"}
                    or item.id in include
                    or item.id in skip
                ):
                    continue
                try:
                    await self.project_root(workspace, item)
                except ProjectQuarantined:
                    continue
                except ProjectStorageMissing:
                    skip.add(item.id)
                except ProjectPathViolation:
                    continue
        await self._require_usable(workspace, skip=skip)
        if not await self._publish(workspace, include_project_ids=include):
            raise ProjectRegistryUnavailable
        storage = self.storage(workspace)
        if not await self.engine_start_safe(storage, workspace, shared=shared_engine()):
            # A registered directory is missing; starting the engine would make
            # Basic Memory recreate it. Stay pending for offline recovery.
            await self._mark_pending({workspace.id})
            return False
        runtime = await self._ensure_runtime(workspace, storage)
        if not runtime.get("running"):
            return False
        try:
            if relocation:
                if not await self._move_intact(workspace, relocation):
                    await self._block_move(workspace, relocation.id)
                if relocation.source_memory_project_id:
                    await self._update_binding(
                        workspace, relocation, runtime.get("url")
                    )
            await self._sync_upstream(workspace)
            records = await self._all_for_workspace(workspace)
            ids = {}
            resolved: dict[str, str] = {}
            for item in records:
                if item.id in skip:
                    continue
                if item.state in {"active", "provisioning"}:
                    external = await self.resolve_memory_id(workspace, item)
                    if not external or external in ids.values():
                        raise ProjectRegistryUnavailable
                    if (
                        relocation
                        and item.id == relocation.project_id
                        and relocation.source_memory_project_id
                        and external != relocation.source_memory_project_id
                    ):
                        raise ProjectRegistryUnavailable
                    ids[item.id] = external
                    root = await self.project_root(workspace, item)
                    resolved[registry_key(str(root))] = external
            deferred: dict[str, str] = {}
            if skip:
                for pending_task in await self._pending_tasks({workspace.id}):
                    if (
                        pending_task.project_id not in skip
                        or not pending_task.source_memory_project_id
                        or not pending_task.source_directory
                    ):
                        continue
                    try:
                        source = self.user_storage(workspace).project_root(
                            pending_task.source_directory
                        )
                        key = registry_key(str(source))
                    except (OSError, RuntimeError, ValueError):
                        continue
                    deferred[key] = str(pending_task.source_memory_project_id)
            await self._verify_registry(
                workspace,
                storage,
                resolved,
                deferred=deferred,
                shared=shared_engine(),
            )
        except ProjectQuarantined as error:
            await self._mark_pending({workspace.id})
            raise ProjectQuarantined from error
        except (ProjectStorageMissing, ProjectPathViolation) as error:
            # A vanished or escaping directory keeps the workspace pending
            # with an explicit, retryable error instead of a generic failure.
            await self._mark_pending({workspace.id})
            raise ProjectStorageMissing from error
        except (OSError, ValueError) as error:
            raise ProjectRegistryUnavailable from error
        async with self._sessions() as session:
            for item in records:
                if item.id in skip:
                    # Another project's unresolved binding is preserved intact,
                    # including its original upstream UUID.
                    continue
                values = (
                    {"state": "active", "memory_project_id": ids[item.id]}
                    if item.id in ids
                    else {
                        "state": "deleted",
                        "is_default": False,
                        "memory_project_id": None,
                    }
                )
                await session.execute(
                    update(Project)
                    .where(Project.workspace_id == workspace.id, Project.id == item.id)
                    .values(**values)
                )
            await session.execute(
                update(Workspace)
                .where(Workspace.id == workspace.id)
                .values(sync_pending=bool(still_pending))
            )
            await session.commit()
        return bool(include) or not still_pending

    async def sync_active(self) -> None:
        """Retry durable registry changes only for already started workspaces."""
        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            if (
                self._active(workspace, self.storage(workspace))
                and not self.lock(workspace).locked()
            ):
                try:
                    await self.synchronize(workspace)
                except (
                    ProjectRegistryUnavailable,
                    ProjectPathViolation,
                    ProjectStorageMissing,
                    OSError,
                    SQLAlchemyError,
                ):
                    # The durable flag remains set for the next pass. A missing
                    # or escaping directory must never stop the background loop.
                    continue

    async def recover(self) -> None:
        """Recover interrupted transitions, restoring idle engines after bound moves."""
        async with self._sessions() as session:
            tasks = list(
                await session.scalars(
                    select(ProjectRenameTask)
                    .where(
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed")
                        )
                    )
                    .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
                )
            )
        for task in tasks:
            async with self._sessions() as session:
                workspace = await session.get(Workspace, task.workspace_id)
            if workspace is None:
                continue
            async with (
                self.coordinate(),
                self.lock(workspace),
                self.project_gate(task.project_id),
            ):
                try:
                    await self._recover_task_locked(workspace, task.id)
                except (
                    ProjectRegistryUnavailable,
                    ProjectStorageMissing,
                    ProjectPathViolation,
                    SQLAlchemyError,
                    OSError,
                    ValueError,
                ) as error:
                    logger.warning(
                        "项目 %s 的迁移任务恢复未完成，稍后重试：%s",
                        task.project_id,
                        error,
                    )
        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            try:
                async with self.coordinate(), self.lock(workspace):
                    if await self._publish(workspace):
                        async with self._sessions() as session:
                            for before, after in [
                                ("provisioning", "active"),
                                ("deleting", "deleted"),
                            ]:
                                await session.execute(
                                    update(Project)
                                    .where(
                                        Project.workspace_id == workspace.id,
                                        Project.state == before,
                                    )
                                    .values(state=after)
                                )
                            await session.commit()
            except (
                ProjectRegistryUnavailable,
                ProjectStorageMissing,
                ProjectPathViolation,
                SQLAlchemyError,
                OSError,
                ValueError,
            ) as error:
                logger.warning(
                    "工作区 %s 的恢复同步未完成，稍后重试：%s",
                    workspace.id,
                    error,
                )
