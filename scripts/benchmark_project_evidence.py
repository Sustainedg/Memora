"""Repeatable R4a.1 baseline benchmark for note save and ownership evidence scans.

Every invocation (including internal worker mode) creates its own fresh
temporary directory and SQLite database, strips inherited MEMORA_/BMP_/
BASIC_MEMORY_ variables, chdirs into the temp root BEFORE importing any memora
module, and verifies DATA_ROOT and resolved project directories stay strictly
inside that temp root.

Uses real FastAPI ASGI routing, real human credentials, real Agent credentials,
real AgentMemory.update, and real production Workspace/Project locks. Prints
only aggregated metrics without note contents, paths, tokens, or response bodies.

Usage:
    python scripts/benchmark_project_evidence.py
    python scripts/benchmark_project_evidence.py --sizes 100 1000 --rounds 5
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import platform
import secrets
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
NOTE_BYTES = 4096
ALLOWED_MODES = ("offline", "online_idle_stub")
_PROBE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "r4a_request_probe", default=None
)
_NOW = time.perf_counter


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _script_sha256() -> str:
    return _sha256_bytes(Path(__file__).resolve().read_bytes())[:16]


def _git_head() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=REPO_ROOT,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            or "unknown"
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _filesystem_hint() -> str:
    system = platform.system()
    if system == "Windows":
        return "NTFS (Windows)"
    if system == "Darwin":
        return "APFS (macOS)"
    return f"POSIX ({system})"


def _clear_platform_env() -> None:
    for key in list(os.environ):
        if key.upper().startswith(("MEMORA_", "BMP_", "BASIC_MEMORY_")):
            os.environ.pop(key, None)


def _clean_subprocess_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(
            ("MEMORA_", "BMP_", "BASIC_MEMORY_", "PYTHONPATH")
        )
    }
    env["PYTHONUTF8"] = "1"
    return env


def _make_note_bytes(index: int, revision: int) -> bytes:
    prefix = f"# 分类 {index:05d} 版本 {revision:05d}\n\n".encode()
    filler = "资料与基准测试内容。".encode()
    repeat = (NOTE_BYTES - len(prefix)) // len(filler)
    payload = (prefix + filler * repeat).ljust(NOTE_BYTES, b" ")
    _require(len(payload) == NOTE_BYTES, "note byte length mismatch")
    payload.decode("utf-8")
    return payload


def _path_for(index: int) -> str:
    return f"分类{index % 10}/中文{index % 7}/稿件{index:05d}.md"


def _validate_args(sizes: list[int], rounds: int, mode: str | None = None) -> None:
    _require(5 <= rounds <= 30, "invalid rounds")
    _require(bool(sizes), "empty sizes")
    for size in sizes:
        _require(10 <= size <= 10000, "invalid size")
    if mode is not None:
        _require(mode in ALLOWED_MODES, "invalid mode")


def _worker_in_temp_root(
    root: Path, size: int, rounds: int, online: bool
) -> dict[str, Any]:
    import httpx
    import memora.api.dependencies as deps
    import memora.application.project_services.ownership as ownership_mod
    from fastapi.testclient import TestClient
    from memora.app import app
    from memora.application.agent_memory import AgentMemory
    from memora.infrastructure.db import session as db
    from memora.infrastructure.notes.filesystem import markdown_files
    from memora.infrastructure.project_storage import directory_manifest

    db_file = (root / "platform.db").resolve()
    _require(
        db.DATA_ROOT.resolve() == root
        and db.engine.url.get_backend_name() == "sqlite"
        and db.engine.url.database is not None
        and Path(db.engine.url.database).resolve() == db_file,
        "data root mismatch",
    )

    asyncio.run(db.upgrade_database())
    svc = deps.projects
    try:
        with TestClient(app) as client, ExitStack() as stack:

            def post_json(
                path: str,
                data: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None,
            ) -> dict[str, Any]:
                resp = client.post(path, json=data, headers=headers)
                _require(resp.is_success, f"setup POST {resp.status_code}")
                return resp.json()

            owner_token = post_json(
                "/api/register",
                {"email": "bench@example.org", "password": secrets.token_hex(16)},
            )["access_token"]
            owner = {"Authorization": f"Bearer {owner_token}"}
            with closing(sqlite3.connect(db_file)) as conn:
                row = conn.execute("SELECT id FROM workspace LIMIT 1").fetchone()
            _require(row is not None, "workspace missing")
            raw_wid = row[0]
            workspace_id = (
                str(UUID(raw_wid))
                if isinstance(raw_wid, str)
                else str(UUID(bytes=raw_wid))
            )

            projects: list[SimpleNamespace] = []
            for role in ("human", "agent"):
                for idx in range(2):
                    item = SimpleNamespace(
                        role=role, auth=owner, external=str(uuid4()), proof={}
                    )
                    payload = {"name": f"基准{role}{idx}", "request_id": str(uuid4())}
                    if role == "human":
                        item.id = post_json("/api/workspace/projects", payload, owner)[
                            "id"
                        ]
                        item.base = "/api/workspace/projects/"
                    else:
                        agent = post_json("/api/workspace/agents", payload, owner)
                        item.id = agent["project_id"]
                        token = post_json(
                            f"/api/workspace/agents/{agent['id']}/credentials",
                            headers=owner,
                        )["token"]
                        item.auth = {"Authorization": f"Bearer {token}"}
                        item.base = "/api/agent/v1/projects/"
                    projects.append(item)

            view = client.get("/api/workspace/storage", headers=owner)
            _require(view.status_code == 200, "storage view failed")
            roots = {row["id"]: row["path"] for row in view.json()["projects"]}
            for item in projects:
                rel_root = roots[item.id]
                _require(not Path(rel_root).is_absolute(), "absolute project path")
                project_root = (root / rel_root).resolve()
                _require(
                    project_root.is_relative_to(root)
                    and project_root.is_dir()
                    and not project_root.is_symlink(),
                    "unexpected project root",
                )
                item.root = project_root
                for i in range(size):
                    rel = _path_for(i)
                    target = item.root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = _make_note_bytes(i, 0)
                    target.write_bytes(data)
                    item.proof[rel] = {
                        "size": len(data),
                        "checksum": _sha256_bytes(data),
                    }
            _require(len({item.root for item in projects}) == 4, "duplicate roots")

            # Pure directory scan BEFORE any refresh_ownership_evidence call.
            def pure_scan() -> tuple[float, int]:
                t0 = _NOW()
                raw = directory_manifest(projects[0].root)
                elapsed_ms = (_NOW() - t0) * 1000
                files = json.loads(raw)["files"]
                total_bytes = sum(int(f["size"]) for f in files)
                _require(
                    len(files) == size and total_bytes == NOTE_BYTES * size,
                    "manifest file set mismatch",
                )
                return elapsed_ms, total_bytes

            first_scan_ms, scan_bytes = pure_scan()
            warm_scans = [pure_scan()[0] for _ in range(rounds)]

            # Seed initial ownership evidence after pure scan measurement.
            for item in projects:
                ok = client.portal.call(
                    svc.refresh_ownership_evidence, workspace_id, item.id
                )
                _require(bool(ok), "seed evidence failed")

            # Instrument REAL production locks without replacing or bypassing them.
            real_acquire = asyncio.Lock.acquire
            real_release = asyncio.Lock.release

            def lock_kind(lock: asyncio.Lock) -> str | None:
                if lock in svc._locks.values():
                    return "workspace"
                if lock in svc._project_locks.values():
                    return "project"
                return None

            async def traced_acquire(lock: asyncio.Lock) -> bool:
                ctx = _PROBE.get()
                kind = lock_kind(lock) if ctx is not None else None
                if kind is None:
                    return await real_acquire(lock)
                t0 = _NOW()
                ok = await real_acquire(lock)
                acquired_at = _NOW()
                ctx[f"{kind}_wait"] += (acquired_at - t0) * 1000
                ctx["acquired"][lock] = (kind, acquired_at)
                ctx[f"{kind}_count"] += 1
                return ok

            def traced_release(lock: asyncio.Lock) -> None:
                ctx = _PROBE.get()
                if ctx is not None and lock in ctx["acquired"]:
                    kind, acquired_at = ctx["acquired"].pop(lock)
                    ctx[f"{kind}_hold"] += (_NOW() - acquired_at) * 1000
                real_release(lock)

            stack.enter_context(patch.object(asyncio.Lock, "acquire", traced_acquire))
            stack.enter_context(patch.object(asyncio.Lock, "release", traced_release))

            real_manifest = ownership_mod.directory_manifest
            real_refresh = svc.refresh_ownership_evidence
            real_agent_update = AgentMemory.update
            real_fs_update = type(markdown_files).update

            def traced_manifest(path: Path) -> str:
                ctx = _PROBE.get()
                t0 = _NOW()
                result = real_manifest(path)
                t1 = _NOW()
                if ctx is not None:
                    ctx["scans"].append((t0, t1))
                return result

            async def traced_refresh(*args: Any, **kwargs: Any) -> bool:
                ok = await real_refresh(*args, **kwargs)
                ctx = _PROBE.get()
                if ctx is not None:
                    ctx["evidence"].append(ok)
                return ok

            async def traced_agent_update(self: Any, *args: Any, **kwargs: Any) -> Any:
                ctx = _PROBE.get()
                if ctx is not None:
                    ctx["agent_calls"] += 1
                return await real_agent_update(self, *args, **kwargs)

            async def traced_fs_update(
                self: Any,
                proj_root: Path,
                rel_path: str,
                content: str,
                *args: Any,
                **kwargs: Any,
            ) -> Any:
                result = await real_fs_update(
                    self, proj_root, rel_path, content, *args, **kwargs
                )
                ctx = _PROBE.get()
                if ctx is not None:
                    item = next(p for p in projects if p.root == proj_root)
                    item.proof[rel_path] = {
                        "checksum": result.sha256,
                        "size": len(content.encode("utf-8")),
                    }
                return result

            stack.enter_context(
                patch.object(ownership_mod, "directory_manifest", traced_manifest)
            )
            stack.enter_context(
                patch.object(svc, "refresh_ownership_evidence", traced_refresh)
            )
            stack.enter_context(
                patch.object(AgentMemory, "update", traced_agent_update)
            )
            stack.enter_context(
                patch.object(type(markdown_files), "update", traced_fs_update)
            )

            # Online idle stub provides independent expected bytes and uses the
            # REAL production _index_checkpoint_matches matcher.
            async def stub_status(
                workspace: Any, external: str
            ) -> dict[str, Any] | None:
                ctx = _PROBE.get()
                if ctx is None:
                    return None
                t0 = _NOW()
                item = next(p for p in projects if p.external == external)
                await asyncio.sleep(0)
                payload = {
                    "phase": "idle",
                    "last_indexed_at": "2026-01-01T00:00:00Z",
                    "total_files": size,
                    "files_on_disk": size,
                    "observed_files": dict(item.proof),
                    "stages": {
                        name: {"phase": "idle", "pending": 0}
                        for name in ("files", "relations", "embeddings")
                    },
                }
                ctx["index_ms"] += (_NOW() - t0) * 1000
                ctx["index_calls"] += 1
                return payload

            async def stub_registry(
                *args: Any, **kwargs: Any
            ) -> list[tuple[str, str, str]]:
                return [
                    (str(n), item.external, str(item.root))
                    for n, item in enumerate(projects)
                ]

            if online:
                stack.enter_context(patch.object(svc, "_registry_rows", stub_registry))
                stack.enter_context(patch.object(svc, "_index_status", stub_status))
                stack.enter_context(
                    patch.object(
                        svc,
                        "_running_url",
                        lambda *a, **kw: "http://127.0.0.1:1" if _PROBE.get() else None,
                    )
                )

            counter = 0
            workloads: dict[str, dict[str, Any]] = {}

            async def run_http() -> None:
                nonlocal counter
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                    trust_env=False,
                ) as http:

                    async def run_batch(
                        jobs: list[tuple[SimpleNamespace, int]],
                    ) -> dict[str, float | int]:
                        nonlocal counter
                        counter += 1
                        prepared = []
                        for item, index in jobs:
                            rel = _path_for(index)
                            data = _make_note_bytes(index, counter)
                            prev = item.proof[rel]["checksum"]
                            digest = _sha256_bytes(data)
                            _require(
                                prev != digest
                                and _sha256_bytes((item.root / rel).read_bytes())
                                == prev,
                                "stale expected digest",
                            )
                            prepared.append(
                                (
                                    item,
                                    rel,
                                    {
                                        "expected_sha256": prev,
                                        "content": data.decode("utf-8"),
                                    },
                                    data,
                                    digest,
                                )
                            )

                        async def send_one(
                            item: SimpleNamespace,
                            rel: str,
                            payload: dict[str, str],
                            data: bytes,
                            digest: str,
                        ) -> dict[str, Any]:
                            ctx: dict[str, Any] = {
                                "scans": [],
                                "evidence": [],
                                "agent_calls": 0,
                                "index_ms": 0.0,
                                "index_calls": 0,
                                "acquired": {},
                                "project_count": 0,
                                "workspace_count": 0,
                                "project_wait": 0.0,
                                "workspace_wait": 0.0,
                                "project_hold": 0.0,
                                "workspace_hold": 0.0,
                            }
                            token = _PROBE.set(ctx)
                            t0 = _NOW()
                            try:
                                resp = await http.put(
                                    f"{item.base}{item.id}/notes/{rel}",
                                    headers=item.auth,
                                    json=payload,
                                )
                            finally:
                                ctx["request_ms"] = (_NOW() - t0) * 1000
                                _PROBE.reset(token)
                            _require(
                                resp.status_code == 200,
                                f"REST PUT {resp.status_code}",
                            )
                            _require(
                                resp.json()["sha256"] == digest,
                                "response digest mismatch",
                            )
                            return ctx

                        t0 = _NOW()
                        rows = await asyncio.gather(
                            *(send_one(*arg) for arg in prepared)
                        )
                        batch_ms = (_NOW() - t0) * 1000
                        for (item, rel, _, data, _), r in zip(
                            prepared, rows, strict=True
                        ):
                            _require(
                                (item.root / rel).read_bytes() == data,
                                "disk content mismatch",
                            )
                            _require(
                                r["project_count"] >= 1 and not r["acquired"],
                                "project lock missing",
                            )
                            _require(
                                r["agent_calls"] == int(item.role == "agent"),
                                "agent path mismatch",
                            )
                            if item.role == "agent":
                                _require(
                                    r["workspace_count"] >= 1, "workspace lock missing"
                                )
                            _require(r["evidence"] == [True], "evidence rejected")
                            expected_scans = 1 + int(online)
                            _require(
                                len(r["scans"]) == expected_scans
                                and r["index_calls"] == int(online),
                                "unexpected scan count",
                            )
                            r["scan_ms"] = 1000 * sum(
                                end - start for start, end in r["scans"]
                            )
                            r["scan_share_pct"] = r["scan_ms"] * 100.0 / r["request_ms"]
                        return {
                            "batch_ms": batch_ms,
                            "max_request_ms": max(r["request_ms"] for r in rows),
                            "slowest_project_wait_ms": max(
                                r["project_wait"] for r in rows
                            ),
                            "slowest_workspace_wait_ms": max(
                                r["workspace_wait"] for r in rows
                            ),
                            "project_hold_ms": statistics.median(
                                r["project_hold"] for r in rows
                            ),
                            "workspace_hold_ms": statistics.median(
                                r["workspace_hold"] for r in rows
                            ),
                            "scan_ms_per_request": statistics.median(
                                r["scan_ms"] for r in rows
                            ),
                            "scan_pct_per_request": statistics.median(
                                r["scan_share_pct"] for r in rows
                            ),
                            "index_adapter_ms": statistics.median(
                                r["index_ms"] for r in rows
                            ),
                            "scans": sum(len(r["scans"]) for r in rows),
                        }

                    for first, second in (projects[:2], projects[2:]):
                        for label, jobs in (
                            ("solo", [(first, 0)]),
                            ("same", [(first, 0), (first, 1)]),
                            ("sibling", [(first, 0), (second, 0)]),
                        ):
                            # Dedicated warmup round before measured samples.
                            await run_batch(jobs)
                            samples = [await run_batch(jobs) for _ in range(rounds)]
                            summary = {
                                key: round(
                                    statistics.median(s[key] for s in samples), 2
                                )
                                for key in samples[0]
                            }
                            summary.update(
                                samples=rounds,
                                batch_ms_min=round(
                                    min(s["batch_ms"] for s in samples), 2
                                ),
                                batch_ms_max=round(
                                    max(s["batch_ms"] for s in samples), 2
                                ),
                            )
                            workloads[f"{first.role}_{label}"] = summary

            client.portal.call(run_http)
            return {
                "mode": "online_idle_stub" if online else "offline",
                "notes": size,
                "note_bytes": NOTE_BYTES,
                "bytes_per_scan_mib": round(scan_bytes / (1024 * 1024), 2),
                "first_scan_after_seed_ms": round(first_scan_ms, 2),
                "warm_scan_ms_median": round(statistics.median(warm_scans), 2),
                "workloads": workloads,
            }
    finally:
        asyncio.run(db.engine.dispose())


def _run_isolated_worker(size: int, rounds: int, mode: str) -> dict[str, Any]:
    _validate_args([size], rounds, mode)
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="memora-r4a1-") as tmp:
        root = Path(tmp).resolve()
        (root / "platform.db").touch(exist_ok=False)
        with contextlib.chdir(root):
            _clear_platform_env()
            os.environ.update(
                MEMORA_DATA_DIR=str(root),
                MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}",
                MEMORA_SECRET_KEY=secrets.token_hex(32),
                MEMORA_AUTO_SYNC_ENGINE="0",
            )
            if str(BACKEND_DIR) not in sys.path:
                sys.path.insert(0, str(BACKEND_DIR))
            return _worker_in_temp_root(root, size, rounds, mode == "online_idle_stub")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes",
        type=int,
        nargs="+",
        default=[100, 1000, 3000],
        help="Synthetic note counts per project (default: 100 1000 3000)",
    )
    parser.add_argument(
        "--rounds",
        type=int,
        default=5,
        help="Measured samples per workload after warmup (5..30, default: 5)",
    )
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=ALLOWED_MODES,
        default=list(ALLOWED_MODES),
        help="Modes to run (default: offline online_idle_stub)",
    )
    parser.add_argument("--_worker-mode", default=None, help=argparse.SUPPRESS)
    parser.add_argument(
        "--_worker-size", type=int, default=None, help=argparse.SUPPRESS
    )
    args = parser.parse_args()

    if args._worker_mode is not None or args._worker_size is not None:
        _require(
            args._worker_mode is not None and args._worker_size is not None,
            "incomplete worker args",
        )
        _validate_args([args._worker_size], args.rounds, args._worker_mode)
        print(
            json.dumps(
                _run_isolated_worker(args._worker_size, args.rounds, args._worker_mode),
                ensure_ascii=False,
            )
        )
        return

    _validate_args(args.sizes, args.rounds)
    results: list[dict[str, Any]] = []
    for mode in args.modes:
        for size in args.sizes:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(Path(__file__).resolve()),
                    "--rounds",
                    str(args.rounds),
                    "--_worker-mode",
                    mode,
                    "--_worker-size",
                    str(size),
                ],
                env=_clean_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=1200,
            )
            _require(proc.returncode == 0, f"worker failed ({proc.returncode})")
            results.append(json.loads(proc.stdout.strip().splitlines()[-1]))

    engine_label = ", ".join(args.modes) + " (real BM not run)"
    report: dict[str, Any] = {
        "os": f"{platform.system()} {platform.release()}",
        "filesystem": f"platform={platform.system()} (filesystem type not probed)",
        "python": platform.python_version(),
        "commit": _git_head(),
        "script_sha256": _script_sha256(),
        "engine_adapter": engine_label,
        "note_bytes": NOTE_BYTES,
        "rounds": args.rounds,
        "results": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - sanitize failure output
        lines = [
            row.lineno
            for row in traceback.extract_tb(exc.__traceback__)
            if row.filename == __file__
        ]
        msg = f" {exc}" if type(exc) is RuntimeError and len(str(exc)) < 48 else ""
        print(f"benchmark failed: {type(exc).__name__} lines={lines}{msg}")
        sys.exit(1)
