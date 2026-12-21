"""Asynchronous, path-confined Markdown file storage."""

import asyncio
import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from uuid import uuid4


class NotePathInvalid(Exception):
    """A note path is invalid or escapes the authorized Project root."""


class NoteNotFound(Exception):
    """The requested Markdown note does not exist."""


class NoteAlreadyExists(Exception):
    """A note already exists at the requested path."""


class NoteConflict(Exception):
    """The stored note changed since the caller last read it."""


@dataclass(frozen=True)
class NoteSnapshot:
    path: str
    content: str
    sha256: str


@dataclass(frozen=True)
class NoteWriteResult:
    path: str
    sha256: str


_write_locks: dict[str, asyncio.Lock] = {}


class MarkdownFileStore:
    """Perform note file I/O only under a single authorized Project root."""

    async def read(self, project_root: Path, note_path: str) -> NoteSnapshot:
        return await asyncio.to_thread(self.read_snapshot, project_root, note_path)

    async def create(
        self, project_root: Path, note_path: str, content: str
    ) -> NoteWriteResult:
        root, target = await asyncio.to_thread(self._resolve, project_root, note_path)
        lock = self._lock(root, target)
        async with lock:
            return await asyncio.to_thread(self._create_resolved, root, target, content)

    async def update(
        self,
        project_root: Path,
        note_path: str,
        content: str,
        expected_sha256: str | None,
        *,
        history: Path | None = None,
    ) -> NoteWriteResult:
        root, target = await asyncio.to_thread(self._resolve, project_root, note_path)
        lock = self._lock(root, target)
        async with lock:
            return await asyncio.to_thread(
                self._update_resolved, root, target, content, expected_sha256, history
            )

    @staticmethod
    def _lock(root: Path, target: Path) -> asyncio.Lock:
        lock_key = f"{root.as_posix().casefold()}:{target.relative_to(root).as_posix().casefold()}"
        return _write_locks.setdefault(lock_key, asyncio.Lock())

    async def delete(
        self, project_root: Path, note_path: str, expected_sha256: str
    ) -> None:
        root, target = await asyncio.to_thread(self._resolve, project_root, note_path)
        async with self._lock(root, target):
            await asyncio.to_thread(self._delete, root, note_path, expected_sha256)

    def _delete(self, root: Path, path: str, expected: str) -> None:
        self._ensure_root_unchanged(root)
        note = self.read_snapshot(root, path)
        if note.sha256 != expected:
            raise NoteConflict
        (root / note.path).unlink()

    def read_snapshot(self, project_root: Path, note_path: str) -> NoteSnapshot:
        root, target = self._resolve(project_root, note_path)
        if target.is_symlink() or not target.is_file():
            raise NoteNotFound
        content = target.read_text("utf-8", errors="replace")
        return NoteSnapshot(
            path=target.relative_to(root).as_posix(),
            content=content,
            sha256=self._digest(content),
        )

    def _create_resolved(
        self, root: Path, target: Path, content: str
    ) -> NoteWriteResult:
        self._ensure_root_unchanged(root)
        # Only the directories below the authorized root may be created.
        target.parent.mkdir(parents=True, exist_ok=True)
        target = self._validate_candidate(root, target)
        # Publish the complete file in one step, without overwriting a competing writer.
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=target.parent,
            suffix=".tmp",
            delete_on_close=False,
        ) as staging:
            staging.write(content)
            staging.close()
            try:
                target.hardlink_to(staging.name)
            except FileExistsError as error:
                raise NoteAlreadyExists from error
        return NoteWriteResult(
            path=target.relative_to(root).as_posix(), sha256=self._digest(content)
        )

    def _update_resolved(
        self,
        root: Path,
        target: Path,
        content: str,
        expected_sha256: str | None,
        history: Path | None = None,
    ) -> NoteWriteResult:
        self._ensure_root_unchanged(root)
        target = self._validate_candidate(root, target)
        if not target.is_file():
            raise NoteNotFound
        current = target.read_text("utf-8", errors="replace")
        if expected_sha256 and self._digest(current) != expected_sha256:
            raise NoteConflict
        if history and current != content:
            folder = self._versions(history, root, target)
            folder.mkdir(parents=True, exist_ok=True)
            revision = folder / f"{time.time_ns()}-{uuid4().hex[:8]}"
            staging = folder / uuid4().hex[:16]
            try:
                staging.write_text(current, encoding="utf-8", newline="")
                staging.replace(revision)
            finally:
                staging.unlink(missing_ok=True)
            for old in self._entries(folder)[30:]:
                old.unlink(missing_ok=True)
        temporary = target.with_name(f".{uuid4().hex}.tmp")
        try:
            temporary.write_text(content, encoding="utf-8", newline="")
            for attempt in range(4):
                try:
                    temporary.replace(target)
                    break
                except PermissionError:
                    # Windows may briefly hold a read handle during indexing.
                    if attempt == 3:
                        raise
                    time.sleep(0.02 * (attempt + 1))
                    if not target.is_file() or self._digest(
                        target.read_text("utf-8", errors="replace")
                    ) != self._digest(current):
                        raise NoteConflict from None
        finally:
            temporary.unlink(missing_ok=True)
        return NoteWriteResult(
            path=target.relative_to(root).as_posix(), sha256=self._digest(content)
        )

    def _versions(self, history: Path, root: Path, target: Path) -> Path:
        folder = history / self._digest(target.relative_to(root).as_posix())[:32]
        if folder.resolve() != folder.absolute():
            raise NotePathInvalid
        return folder

    @staticmethod
    def _entries(folder: Path) -> list[Path]:
        if not folder.is_dir():
            return []
        return sorted(
            (
                p
                for p in folder.iterdir()
                if re.fullmatch(r"[0-9]+-[0-9a-f]{8}", p.name)
                and not p.is_symlink()
                and p.is_file()
            ),
            reverse=True,
        )

    def revisions(
        self, root: Path, path: str, history: Path, revision: str | None
    ) -> list[dict[str, object]] | dict[str, str]:
        root, target = self._resolve(root, path)
        entries = self._entries(self._versions(history, root, target))
        if revision is None:
            return [
                {
                    "id": p.name,
                    "timestamp": int(p.name.split("-")[0]) // 1000000,
                    "size": p.stat().st_size,
                }
                for p in entries
            ]
        for p in entries:
            if p.name == revision:
                return {"content": p.read_text("utf-8")}
        raise NoteNotFound

    @staticmethod
    def _digest(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _authorized_root(project_root: Path) -> Path:
        """Return the root only when it is the same directory that was authorized.

        Resolving first would hide a replacement: a Junction or symlink swapped
        in after the authorization check would silently point the write at
        another project. The path itself must therefore still be a real
        directory that resolves to its own location.
        """
        root = Path(project_root)
        if not root.is_absolute():
            raise NotePathInvalid
        if root.is_symlink() or root.is_junction():
            raise NotePathInvalid
        try:
            resolved = root.resolve()
        except OSError as error:
            raise NoteNotFound from error
        if os.path.normcase(str(resolved)) != os.path.normcase(str(root)):
            raise NotePathInvalid
        if not root.is_dir():
            raise NoteNotFound
        return root

    @staticmethod
    def _resolve(
        project_root: Path, note_path: str, *, attachment: bool = False
    ) -> tuple[Path, Path]:
        root = MarkdownFileStore._authorized_root(project_root)
        if not note_path or "\\" in note_path or "\x00" in note_path:
            raise NotePathInvalid
        relative = PurePosixPath(note_path)
        if (
            relative.is_absolute()
            or any(part in {"", ".", ".."} for part in note_path.split("/"))
            or any(":" in part for part in relative.parts)
        ):
            raise NotePathInvalid
        allowed = (
            {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf"}
            if attachment
            else {".md"}
        )
        if relative.suffix.lower() not in allowed or not relative.name.strip():
            raise NotePathInvalid
        candidate = root.joinpath(*relative.parts)
        resolved = MarkdownFileStore._validate_candidate(root, candidate)
        return root, resolved

    def attachment(self, root: Path, path: str) -> bytes:
        _, target = self._resolve(root, path, attachment=True)
        if not target.is_file():
            raise NoteNotFound
        with target.open("rb") as stream:
            data = stream.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise NotePathInvalid
        return data

    @staticmethod
    def _ensure_root_unchanged(root: Path) -> None:
        """Reject a write whose authorized Project root changed after the check.

        Recreating the root would resurrect a directory the operator removed,
        and following a replacement link would write into another project, so
        both are reported instead of repaired.
        """
        if root.is_symlink() or root.is_junction() or not root.is_dir():
            raise NoteNotFound
        try:
            if os.path.normcase(str(root.resolve())) != os.path.normcase(str(root)):
                raise NotePathInvalid
        except OSError as error:
            raise NoteNotFound from error

    @staticmethod
    def _validate_candidate(root: Path, candidate: Path) -> Path:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            raise NotePathInvalid
        parent = candidate.parent
        while parent != root:
            if parent.is_symlink() or parent == parent.parent:
                raise NotePathInvalid
            parent = parent.parent
        if candidate.is_symlink():
            raise NotePathInvalid
        return resolved


markdown_files = MarkdownFileStore()
