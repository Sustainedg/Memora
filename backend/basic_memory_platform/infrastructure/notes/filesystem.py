"""Asynchronous, path-confined Markdown file storage."""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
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
        return await asyncio.to_thread(self._read, project_root, note_path)

    async def create(
        self, project_root: Path, note_path: str, content: str
    ) -> NoteWriteResult:
        root, target = await asyncio.to_thread(
            self._resolve, project_root, note_path
        )
        lock_key = f"{root.as_posix().casefold()}:{target.relative_to(root).as_posix().casefold()}"
        lock = _write_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            return await asyncio.to_thread(
                self._create_resolved, root, target, content
            )

    async def update(
        self,
        project_root: Path,
        note_path: str,
        content: str,
        expected_sha256: str | None,
    ) -> NoteWriteResult:
        root, target = await asyncio.to_thread(
            self._resolve, project_root, note_path
        )
        lock_key = f"{root.as_posix().casefold()}:{target.relative_to(root).as_posix().casefold()}"
        lock = _write_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            return await asyncio.to_thread(
                self._update_resolved, root, target, content, expected_sha256
            )

    def _read(self, project_root: Path, note_path: str) -> NoteSnapshot:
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
        target.parent.mkdir(parents=True, exist_ok=True)
        target = self._validate_candidate(root, target)
        try:
            with target.open("x", encoding="utf-8", newline="") as note_file:
                note_file.write(content)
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
    ) -> NoteWriteResult:
        target = self._validate_candidate(root, target)
        if not target.is_file():
            raise NoteNotFound
        current = target.read_text("utf-8", errors="replace")
        if expected_sha256 and self._digest(current) != expected_sha256:
            raise NoteConflict
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(content, encoding="utf-8", newline="")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return NoteWriteResult(
            path=target.relative_to(root).as_posix(), sha256=self._digest(content)
        )

    @staticmethod
    def _digest(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _resolve(project_root: Path, note_path: str) -> tuple[Path, Path]:
        root = project_root.resolve()
        if not note_path or "\\" in note_path or "\x00" in note_path:
            raise NotePathInvalid
        relative = PurePosixPath(note_path)
        if (
            relative.is_absolute()
            or any(part in {"", ".", ".."} for part in note_path.split("/"))
            or any(":" in part for part in relative.parts)
        ):
            raise NotePathInvalid
        if relative.suffix.lower() != ".md" or not relative.name.strip():
            raise NotePathInvalid
        candidate = root.joinpath(*relative.parts)
        resolved = MarkdownFileStore._validate_candidate(root, candidate)
        return root, resolved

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
