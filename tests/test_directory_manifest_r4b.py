"""Byte-for-byte equivalence and safety tests for R4b directory_manifest."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memora.infrastructure import project_storage
from memora.infrastructure.project_storage import (
    StorageConflict,
    StoragePathViolation,
    directory_manifest,
)


def _reference_manifest(path: Path) -> str:
    """Frozen pre-R4b reference implementation for exact byte-level comparison."""
    root = Path(path)
    if project_storage._is_link(root) or not root.is_dir():
        raise StoragePathViolation("项目目录无效")
    identity = root.stat(follow_symlinks=False)
    files: list[dict[str, object]] = []
    directories: list[str] = []

    def fail(error: OSError) -> None:
        raise StorageConflict("项目目录扫描失败") from error

    for current, names, filenames in os.walk(root, followlinks=False, onerror=fail):
        directory = Path(current)
        if project_storage._is_link(directory) or not directory.is_dir():
            raise StoragePathViolation("项目目录包含符号链接、联接点或文件")
        relative = directory.relative_to(root).as_posix()
        if relative != ".":
            directories.append(relative)
        for name in [*names, *filenames]:
            entry = directory / name
            if project_storage._is_link(entry):
                raise StoragePathViolation("项目目录包含符号链接或联接点")
            if entry.exists() and not (entry.is_dir() or entry.is_file()):
                raise StoragePathViolation("项目目录包含无法识别的条目")
        names.sort()
        for name in sorted(filenames):
            file = directory / name
            if project_storage._is_link(file) or not file.is_file():
                raise StoragePathViolation("项目目录包含符号链接或非普通文件")
            digest = hashlib.sha256()
            with file.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            files.append(
                {
                    "path": file.relative_to(root).as_posix(),
                    "sha256": digest.hexdigest(),
                    "size": file.stat().st_size,
                }
            )
    if not os.path.samestat(identity, root.stat(follow_symlinks=False)):
        raise StorageConflict("扫描时项目目录已被替换")
    return json.dumps(
        {
            "root": [identity.st_dev, identity.st_ino],
            "directories": sorted(directories),
            "files": files,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


class DirectoryManifestR4bTests(unittest.TestCase):
    def test_exact_byte_equivalence_with_unicode_empty_and_large_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "项目根目录"
            (root / "空目录" / "嵌套空").mkdir(parents=True)
            (root / "a-dir").mkdir()
            (root / "b-中文").mkdir()
            (root / "空文件.md").write_bytes(b"")
            (root / "根笔记.md").write_text("# 标题\n内容\n", encoding="utf-8")
            (root / "a-dir" / "second.md").write_text("beta", encoding="utf-8")
            (root / "a-dir" / "first.md").write_text("alpha", encoding="utf-8")
            (root / "b-中文" / "附件.bin").write_bytes(b"\x00\xff" * (600 * 1024))

            expected = _reference_manifest(root)
            actual = directory_manifest(root)
            self.assertEqual(actual.encode("utf-8"), expected.encode("utf-8"))

    def test_same_size_same_mtime_content_change_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            note = root / "note.md"
            note.write_bytes(b"aaaa")
            before = directory_manifest(root)
            stat_before = note.stat()

            note.write_bytes(b"bbbb")
            os.utime(note, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
            after = directory_manifest(root)
            self.assertNotEqual(after, before)

    def test_root_replacement_during_scan_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            other = Path(tmp) / "other"
            root.mkdir()
            other.mkdir()
            (root / "a.md").write_bytes(b"hello")
            real_stat = os.stat
            real_scandir = os.scandir
            scanned = False

            def swap_after_scan(target, *args, **kwargs):
                if scanned and Path(target) == root:
                    return real_stat(other, *args, **kwargs)
                return real_stat(target, *args, **kwargs)

            def mark_scandir(target, *args, **kwargs):
                nonlocal scanned
                result = real_scandir(target, *args, **kwargs)
                scanned = True
                return result

            with (
                patch.object(os, "scandir", side_effect=mark_scandir),
                patch.object(os, "stat", side_effect=swap_after_scan),
                patch.object(Path, "stat", new=swap_after_scan),
                self.assertRaises(StorageConflict),
            ):
                directory_manifest(root)

    def test_scandir_read_error_raises_conflict_without_partial_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ok.md").write_bytes(b"ok")
            with (
                patch.object(os, "scandir", side_effect=PermissionError("denied")),
                self.assertRaises(StorageConflict),
            ):
                directory_manifest(root)

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_windows_junction_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            outside = Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "secret.md").write_bytes(b"secret")
            junction = root / "link"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest("mklink /J unavailable")
            try:
                with self.assertRaises(StoragePathViolation):
                    directory_manifest(root)
            finally:
                os.rmdir(junction)

    def test_file_renamed_after_close_is_rejected(self) -> None:
        import contextlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a.md"
            first.write_bytes(b"alpha")
            original = Path.open
            hit: list[bool] = []

            @contextlib.contextmanager
            def observed(p, *args, **kw):
                with original(p, *args, **kw) as handle:
                    yield handle
                if p == first and not hit:
                    hit.append(True)
                    first.rename(root / "moved.md")

            with (
                patch.object(Path, "open", observed),
                self.assertRaises(StorageConflict),
            ):
                directory_manifest(root)
            self.assertEqual(hit, [True])

    def test_file_swapped_with_equal_length_after_close_is_rejected(self) -> None:
        import contextlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            first = root / "a.md"
            # Keep the source outside the scan. Its disappearance must not cause
            # a second, unrelated StorageConflict when the scanner reaches it.
            replacement = Path(tmp) / "tmp-swap"
            first.write_bytes(b"alpha")
            replacement.write_bytes(b"omega")
            self.assertEqual(first.stat().st_size, replacement.stat().st_size)
            self.assertFalse(first.samefile(replacement))
            original = Path.open
            hit: list[bool] = []

            @contextlib.contextmanager
            def observed(p, *args, **kw):
                with original(p, *args, **kw) as handle:
                    yield handle
                if p == first and not hit:
                    hit.append(True)
                    os.replace(replacement, first)

            with (
                patch.object(Path, "open", observed),
                self.assertRaises(StorageConflict),
            ):
                directory_manifest(root)
            self.assertEqual(hit, [True])

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_subdirectory_replaced_with_junction_after_listing_is_rejected(
        self,
    ) -> None:
        import contextlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            first = root / "a.md"
            first.write_bytes(b"alpha")
            child = root / "child"
            child.mkdir()
            (root / "other").mkdir()
            original = Path.open
            hit: list[bool] = []

            @contextlib.contextmanager
            def observed(p, *args, **kw):
                with original(p, *args, **kw) as handle:
                    yield handle
                if p == first and not hit:
                    hit.append(True)
                    child.rmdir()
                    res = subprocess.run(
                        ["cmd.exe", "/d", "/c", "mklink", "/J", "child", "other"],
                        cwd=root,
                        capture_output=True,
                    )
                    if res.returncode != 0:
                        self.skipTest("mklink /J unavailable")
                    self.assertTrue(child.is_junction())

            try:
                with (
                    patch.object(Path, "open", observed),
                    self.assertRaises(StoragePathViolation),
                ):
                    directory_manifest(root)
                self.assertEqual(hit, [True])
            finally:
                if child.is_junction():
                    child.rmdir()

    def test_deep_tree_matches_reference_under_low_recursion_limit(self) -> None:
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            child = root
            for _ in range(72):
                child /= "a"
                child.mkdir()
            (child / "z.md").write_bytes(b"123")
            limit = sys.getrecursionlimit()
            try:
                sys.setrecursionlimit(64)
                expected = _reference_manifest(root)
                actual = directory_manifest(root)
            finally:
                sys.setrecursionlimit(limit)
            self.assertEqual(actual.encode("utf-8"), expected.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
