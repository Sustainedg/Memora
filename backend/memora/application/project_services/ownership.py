"""Project directory ownership evidence and index checkpoint verification."""

from __future__ import annotations

import asyncio
import json
import os
import unicodedata
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.infrastructure.db.models import (
    Project,
    ProjectOwnershipEvidence,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.project_storage import (
    StorageConflict,
    StoragePathViolation,
    directory_manifest,
    directory_root_identity,
    manifest_root_identity,
)

UNRESOLVED_RENAME_STAGES: tuple[str, ...] = (
    "prepared",
    "directory_moved",
    "committed",
    "blocked",
)

WorkspaceLockFn = Callable[[str], asyncio.Lock]
ProjectGateFn = Callable[[str], AbstractAsyncContextManager[None]]
ProjectRootFn = Callable[[Workspace, Project], Awaitable[Path]]
RunningUrlFn = Callable[[Workspace], str | None]
RegistryRowsFn = Callable[[Workspace], Awaitable[list[tuple[int, str, str]] | None]]
IndexStatusFn = Callable[[Workspace, str], Awaitable[dict[str, object] | None]]
CheckpointMatchesFn = Callable[[dict[str, object], str], bool]
FinalizeCheckpointFn = Callable[[str, str], Awaitable[bool]]
DeferCheckpointFn = Callable[[str, str], Awaitable[None]]


def _registry_key(raw: str) -> str:
    """Normalize one engine path so registrations can be compared exactly."""
    return os.path.normcase(str(Path(raw).resolve()))


def manifest_files(manifest: str) -> dict[str, tuple[str, int]] | None:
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


def index_checkpoint_matches(status: dict[str, object], manifest: str) -> bool:
    """Prove Basic Memory finished normalizing exactly this directory state."""
    files = manifest_files(manifest)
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


class ProjectOwnershipService:
    """Manage directory ownership proofs, root identity checks, and checkpoints."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None,
        workspace_lock: WorkspaceLockFn,
        project_gate: ProjectGateFn,
        project_root: ProjectRootFn,
        running_url: RunningUrlFn,
        registry_rows: RegistryRowsFn,
        index_status: IndexStatusFn,
        missing_error: type[Exception],
        path_violation_error: type[Exception],
        quarantined_error: type[Exception],
        checkpoint_matches: CheckpointMatchesFn = index_checkpoint_matches,
        finalize_checkpoint: FinalizeCheckpointFn | None = None,
        defer_checkpoint: DeferCheckpointFn | None = None,
    ) -> None:
        self._sessions = session_factory
        self._workspace_lock = workspace_lock
        self._project_gate = project_gate
        self._project_root = project_root
        self._running_url = running_url
        self._registry_rows = registry_rows
        self._index_status = index_status
        self._missing_error = missing_error
        self._path_violation_error = path_violation_error
        self._quarantined_error = quarantined_error
        self._checkpoint_matches = checkpoint_matches
        self._finalize_checkpoint: FinalizeCheckpointFn = (
            finalize_checkpoint or self.finalize_ownership_checkpoint
        )
        self._defer_checkpoint: DeferCheckpointFn = (
            defer_checkpoint or self.defer_first_index_checkpoint
        )
        self._recoverable_root_errors: tuple[type[BaseException], ...] = (
            path_violation_error,
            missing_error,
            StorageConflict,
            StoragePathViolation,
            ValueError,
            OSError,
        )
        self._recoverable_rescan_errors: tuple[type[BaseException], ...] = (
            missing_error,
            StorageConflict,
            StoragePathViolation,
            ValueError,
            OSError,
        )
        self._recoverable_finalize_errors: tuple[type[BaseException], ...] = (
            path_violation_error,
            missing_error,
            OSError,
            ValueError,
        )

    async def verify_root_identity(
        self, workspace: Workspace, project: Project, root: Path
    ) -> None:
        """Never trust a directory at the registered path without its identity."""
        if self._sessions is None:
            return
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
            raise self._quarantined_error
        expected = manifest_root_identity(evidence.manifest)
        if expected is None:
            return
        actual = await asyncio.to_thread(directory_root_identity, root)
        if actual is None:
            raise self._missing_error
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
        raise self._quarantined_error

    async def bound_memory_id(
        self, workspace: Workspace, project: Project, root: Path
    ) -> str | None:
        rows = await self._registry_rows(workspace)
        if rows is None:
            return None
        key = _registry_key(str(root))
        matches = [external for _, external, path in rows if _registry_key(path) == key]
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
        if self._sessions is None:
            return False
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
                    ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
                )
                .limit(1)
            )
            if pending is not None:
                return False
        try:
            root = await self._project_root(workspace, project)
            manifest = await asyncio.to_thread(directory_manifest, root)
        except self._recoverable_root_errors:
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
                    ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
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
        runtime_url = self._running_url(workspace)
        # Offline is not proof that a deferred snapshot is quiescent: once a
        # checkpoint has been deferred, only a live engine reporting a fully
        # idle index over that exact snapshot may adopt it.
        approved = runtime_url is None and old_pending is None
        if runtime_url is not None:
            external = await self.bound_memory_id(workspace, project, root)
            if external is not None:
                status = await self._index_status(workspace, external)
                if status is not None and self._checkpoint_matches(status, manifest):
                    try:
                        after = await asyncio.to_thread(directory_manifest, root)
                    except self._recoverable_rescan_errors:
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
                    ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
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
        if self._sessions is None:
            return False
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
            self._workspace_lock(workspace.id),
            self._project_gate(normalized_id),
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
                        ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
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
                root = await self._project_root(workspace, current)
                manifest = await asyncio.to_thread(directory_manifest, root)
            except self._recoverable_root_errors:
                return False
            runtime_url = self._running_url(workspace)
            # Finalizing a deferred checkpoint always requires a live engine to
            # prove the index is idle over this exact snapshot. Offline never
            # approves: a stopped engine says nothing about what it will rewrite.
            approved = False
            if runtime_url is not None:
                external = await self.bound_memory_id(workspace, current, root)
                if external is not None:
                    status = await self._index_status(workspace, external)
                    if status is not None and self._checkpoint_matches(
                        status, manifest
                    ):
                        try:
                            after = await asyncio.to_thread(directory_manifest, root)
                        except self._recoverable_rescan_errors:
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
                        ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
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
                            ProjectOwnershipEvidence.pending_checkpoint_at.is_not(None),
                            ProjectOwnershipEvidence.quarantined_at.is_(None),
                            Project.state == "active",
                        )
                    )
                ).all()
            )
        for workspace_id, project_id in rows:
            try:
                await self._finalize_checkpoint(workspace_id, project_id)
            except self._recoverable_finalize_errors:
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
                await self._defer_checkpoint(workspace_id, project_id)
            except self._recoverable_root_errors:
                continue

    async def defer_first_index_checkpoint(
        self, workspace_id: str, project_id: str
    ) -> None:
        """Open a deferred checkpoint for a same-file-set metadata rewrite."""
        if self._sessions is None:
            return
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
                    ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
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
        if self._running_url(workspace) is None:
            return
        try:
            root = await self._project_root(workspace, project)
            manifest = await asyncio.to_thread(directory_manifest, root)
        except self._recoverable_root_errors:
            return
        if manifest == evidence.manifest:
            return
        recorded = manifest_files(evidence.manifest)
        current = manifest_files(manifest)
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
