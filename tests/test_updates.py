"""Offline tests for the platform self-upgrade: releases, jobs and routes."""

import asyncio
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "BMP_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="bmp-updates-")) / "data")
)
os.environ.setdefault("BMP_SECRET_KEY", "test-only-platform-signing-secret")
os.environ.setdefault("BMP_DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from basic_memory_platform import __version__  # noqa: E402
from basic_memory_platform.api import updates as updates_api  # noqa: E402
from basic_memory_platform.application.updates import (  # noqa: E402
    KEEP_RELEASES,
    UpdateBusy,
    UpdateJob,
    UpdateService,
)
from basic_memory_platform.auth import authenticated_user  # noqa: E402
from basic_memory_platform.infrastructure.runtime import releases  # noqa: E402
from basic_memory_platform.infrastructure.runtime.releases import (  # noqa: E402
    ReleaseError,
)
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def release_document(
    version: str = "0.2.0", digest: str | None = None, notes: str | None = None
) -> dict[str, object]:
    """A GitHub release document that carries one installable wheel."""
    name = f"basic_memory_platform-{version}-py3-none-any.whl"
    body = notes if notes is not None else f"sha256: {digest or 'a' * 64}"
    return {
        "tag_name": f"v{version}",
        "name": f"平台 {version}",
        "body": body,
        "published_at": "2026-01-01T00:00:00Z",
        "assets": [
            {
                "name": name,
                "browser_download_url": f"https://example.com/{name}",
                "size": 2048,
            }
        ],
    }


def wheel_bytes(version: str = "0.2.0") -> bytes:
    """A wheel-shaped archive that passes the payload verification."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("basic_memory_platform/__init__.py", "__version__ = 'x'\n")
        bundle.writestr(
            f"basic_memory_platform-{version}.dist-info/METADATA",
            f"Name: basic-memory-platform\nVersion: {version}\n",
        )
    return buffer.getvalue()


class ReleaseParsingTests(unittest.TestCase):
    def test_the_running_version_is_a_version_number(self):
        self.assertIsNotNone(releases.normalize_version(__version__))

    def test_version_tags_and_comparison(self):
        self.assertEqual(releases.normalize_version("v0.2.0"), "0.2.0")
        self.assertEqual(releases.normalize_version("1.10"), "1.10")
        self.assertIsNone(releases.normalize_version("release-2026"))
        self.assertIsNone(releases.normalize_version(""))
        self.assertTrue(releases.version_gt("0.10.0", "0.9.9"))
        self.assertTrue(releases.version_gt("1.0.1", "1.0"))
        self.assertFalse(releases.version_gt("1.0", "1.0.0"))
        self.assertTrue(releases.version_eq("1.0", "1.0.0"))
        self.assertFalse(releases.version_eq("1.0.1", "1.0.0"))

    def test_release_document_becomes_installable_release(self):
        release = releases.parse_release(release_document(digest="B" * 64))
        self.assertIsNotNone(release)
        assert release is not None
        self.assertEqual(release.version, "0.2.0")
        self.assertEqual(release.sha256, "b" * 64)
        self.assertEqual(
            release.asset_name, "basic_memory_platform-0.2.0-py3-none-any.whl"
        )
        self.assertEqual(release.summary()["version"], "0.2.0")

    def test_release_without_wheel_is_not_installable(self):
        document = release_document()
        document["assets"] = []
        self.assertIsNone(releases.parse_release(document))
        document = release_document()
        document["tag_name"] = "nightly"
        self.assertIsNone(releases.parse_release(document))

    def test_digest_is_read_from_the_release_notes(self):
        self.assertEqual(
            releases._digest_from_notes("说明\nsha256: " + "c" * 64),
            "c" * 64,
        )
        self.assertEqual(
            releases._digest_from_notes("sha256：" + "d" * 64),
            "d" * 64,
        )
        self.assertIsNone(releases._digest_from_notes("没有摘要"))

    def test_pointer_round_trip_and_installed_ordering(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertIsNone(releases.read_pointer(root))
            releases.write_pointer(root, "0.2.0")
            pointer = releases.read_pointer(root)
            self.assertIsNotNone(pointer)
            assert pointer is not None
            self.assertEqual(pointer.version, "0.2.0")
            self.assertEqual(
                Path(pointer.path), releases.release_directory(root, "0.2.0")
            )
            for version in ("0.9.0", "0.10.0", "0.2.0"):
                releases.release_directory(root, version).mkdir(parents=True)
            self.assertEqual(
                releases.installed_versions(root), ["0.10.0", "0.9.0", "0.2.0"]
            )


class DownloadAndExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_digest_mismatch_is_refused(self):
        release = releases.parse_release(release_document(digest="a" * 64))
        assert release is not None
        response = releases.httpx.Response(
            200,
            content=b"not the wheel",
            request=releases.httpx.Request("GET", "https://example.com/wheel"),
        )
        with (
            patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)),
            self.assertRaises(ReleaseError) as error,
        ):
            await releases.download(release)
        self.assertIn("sha256", str(error.exception))

    async def test_empty_download_is_refused(self):
        release = releases.parse_release(release_document())
        assert release is not None
        response = releases.httpx.Response(
            200,
            content=b"",
            request=releases.httpx.Request("GET", "https://example.com/wheel"),
        )
        with (
            patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)),
            self.assertRaises(ReleaseError),
        ):
            await releases.download(release)

    def test_escaping_paths_and_links_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "release"
            for name in ("../escape.txt", "/absolute.txt"):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as bundle:
                    bundle.writestr(name, "payload")
                with self.assertRaises(ReleaseError):
                    releases.extract_wheel(buffer.getvalue(), destination)
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as bundle:
                info = zipfile.ZipInfo("basic_memory_platform/link")
                info.external_attr = 0o120777 << 16
                bundle.writestr(info, "target")
            with self.assertRaises(ReleaseError):
                releases.extract_wheel(buffer.getvalue(), destination)

    def test_payload_verification_requires_the_platform_package(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "release"
            with self.assertRaises(ReleaseError):
                releases.verify_release(destination)
            releases.extract_wheel(wheel_bytes(), destination)
            releases.verify_release(destination)


class UpdateServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = UpdateService(self.root)
        self.addAsyncCleanup(self.service.close)

    async def test_install_switches_pointer_and_records_stages(self):
        release = releases.parse_release(release_document())
        assert release is not None
        with (
            patch.object(
                releases, "latest_release", new=AsyncMock(return_value=release)
            ),
            patch.object(
                releases,
                "download",
                new=AsyncMock(return_value=wheel_bytes()),
            ),
            patch.object(releases, "verify_import", new=AsyncMock()),
            patch.object(releases, "upgrade_database", new=AsyncMock()),
            patch.object(releases, "schedule_restart") as restart,
        ):
            job = await self.service.install()
            await asyncio.wait_for(self.service._task, 5)
        self.assertEqual(job.status, "running")
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "succeeded")
        self.assertEqual(self.service.current.version, "0.2.0")
        self.assertTrue(self.service.current.stages)
        pointer = releases.read_pointer(self.root)
        self.assertIsNotNone(pointer)
        assert pointer is not None
        self.assertEqual(pointer.version, "0.2.0")
        restart.assert_called_once()

    async def test_failed_digest_leaves_the_pointer_untouched(self):
        release = releases.parse_release(release_document(digest="a" * 64))
        assert release is not None
        with (
            patch.object(
                releases, "latest_release", new=AsyncMock(return_value=release)
            ),
            patch.object(
                releases,
                "download",
                new=AsyncMock(
                    side_effect=ReleaseError(
                        "更新包校验失败（sha256 不匹配），已拒绝安装"
                    )
                ),
            ),
        ):
            await self.service.install()
            await asyncio.wait_for(self.service._task, 5)
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "failed")
        self.assertIn("sha256", self.service.current.error or "")
        self.assertIsNone(releases.read_pointer(self.root))

    async def test_rollback_switches_to_an_installed_release(self):
        directory = releases.release_directory(self.root, "0.1.0")
        (directory / releases.PACKAGE).mkdir(parents=True)
        (directory / releases.PACKAGE / "__init__.py").write_text("", encoding="utf-8")
        with patch.object(releases, "schedule_restart") as restart:
            await self.service.rollback("0.1.0")
            await asyncio.wait_for(self.service._task, 5)
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "succeeded")
        self.assertEqual(self.service.current.version, "0.1.0")
        pointer = releases.read_pointer(self.root)
        self.assertIsNotNone(pointer)
        assert pointer is not None
        self.assertEqual(pointer.version, "0.1.0")
        restart.assert_called_once()

    async def test_rollback_to_a_missing_release_fails(self):
        await self.service.rollback("9.9.9")
        await asyncio.wait_for(self.service._task, 5)
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "failed")
        self.assertIsNone(releases.read_pointer(self.root))

    async def test_a_second_job_is_refused_while_one_runs(self):
        release = releases.parse_release(release_document())
        assert release is not None
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def slow_download(_release):
            entered.set()
            await finish.wait()
            return wheel_bytes()

        with (
            patch.object(
                releases, "latest_release", new=AsyncMock(return_value=release)
            ),
            patch.object(
                releases, "download", new=AsyncMock(side_effect=slow_download)
            ),
        ):
            await self.service.install()
            await asyncio.wait_for(entered.wait(), 5)
            with self.assertRaises(UpdateBusy):
                await self.service.install()
            finish.set()
            await asyncio.wait_for(self.service._task, 5)

    async def test_interrupted_job_is_recovered_on_startup(self):
        stale = UpdateJob(action="install", target="0.2.0")
        (self.root / "update.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        recovered = UpdateService(self.root)
        await recovered.recover()
        self.assertIsNotNone(recovered.current)
        assert recovered.current is not None
        self.assertEqual(recovered.current.status, "interrupted")
        self.assertIsNotNone(recovered.current.finished_at)

    async def test_overview_reports_pointer_and_pending_restart(self):
        releases.write_pointer(self.root, "9.9.9")
        overview = await self.service.overview()
        self.assertEqual(overview["pointer"], "9.9.9")
        self.assertTrue(overview["pending_restart"])
        self.assertIn("version", overview)

    async def test_old_releases_are_pruned_but_the_running_one_stays(self):
        for version in ("0.1.0", "0.2.0", "0.3.0", "0.4.0", "0.5.0"):
            releases.release_directory(self.root, version).mkdir(parents=True)
        self.service._prune("0.5.0")
        remaining = releases.installed_versions(self.root)
        self.assertEqual(remaining[:KEEP_RELEASES], ["0.5.0", "0.4.0", "0.3.0"])
        self.assertLessEqual(len(remaining), KEEP_RELEASES + 1)
        for version in remaining:
            if version == __version__:
                continue
            self.assertIn(version, ["0.5.0", "0.4.0", "0.3.0"])


class UpdateRouteTests(unittest.TestCase):
    def setUp(self):
        self.service = UpdateService(Path(tempfile.mkdtemp(prefix="bmp-updates-")))
        self.application = FastAPI()
        self.application.include_router(updates_api.router)
        self.application.state.updates = self.service
        self.application.dependency_overrides[updates_api._service] = lambda: (
            self.service
        )
        self.client = TestClient(self.application)

    def _as(self, is_admin: bool):
        self.application.dependency_overrides[authenticated_user] = lambda: type(
            "Account", (), {"is_admin": is_admin, "id": "u1"}
        )()

    def test_anonymous_callers_are_refused(self):
        self.assertEqual(self.client.get("/api/admin/update").status_code, 401)
        self.assertEqual(self.client.post("/api/admin/update/install").status_code, 401)

    def test_members_cannot_reach_the_upgrade_routes(self):
        self._as(False)
        for method, url in (
            ("get", "/api/admin/update"),
            ("get", "/api/admin/update/check"),
            ("get", "/api/admin/update/job"),
            ("post", "/api/admin/update/install"),
            ("post", "/api/admin/update/rollback?version=0.1.0"),
            ("post", "/api/admin/update/restart"),
        ):
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 403, url)

    def test_administrators_see_the_upgrade_state(self):
        self._as(True)
        response = self.client.get("/api/admin/update")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("version", response.json())

    def test_check_reports_a_release_repository_failure_as_bad_gateway(self):
        self._as(True)
        with patch.object(
            releases,
            "latest_release",
            new=AsyncMock(side_effect=ReleaseError("访问 GitHub 失败")),
        ):
            response = self.client.get("/api/admin/update/check")
        self.assertEqual(response.status_code, 502)

    def test_check_reports_the_latest_version(self):
        self._as(True)
        release = releases.parse_release(release_document())
        assert release is not None
        with patch.object(
            releases, "latest_release", new=AsyncMock(return_value=release)
        ):
            response = self.client.get("/api/admin/update/check")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["latest"], "0.2.0")

    def test_install_accepts_a_version_and_rejects_a_broken_one(self):
        self._as(True)
        with patch.object(
            self.service,
            "install",
            new=AsyncMock(return_value=UpdateJob(action="install")),
        ):
            response = self.client.post("/api/admin/update/install?version=0.2.0")
            self.assertEqual(response.status_code, 202)
            broken = self.client.post("/api/admin/update/install?version=not-a-version")
            self.assertEqual(broken.status_code, 422)

    def test_a_running_job_conflicts(self):
        self._as(True)
        with patch.object(
            self.service, "install", new=AsyncMock(side_effect=UpdateBusy)
        ):
            response = self.client.post("/api/admin/update/install")
        self.assertEqual(response.status_code, 409)

    def test_restart_is_accepted(self):
        self._as(True)
        with patch.object(self.service, "restart", new=AsyncMock()):
            response = self.client.post("/api/admin/update/restart")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"status": "restarting"})

    def test_job_endpoint_returns_the_current_job(self):
        self._as(True)
        self.assertIsNone(self.client.get("/api/admin/update/job").json())
        job = UpdateJob(action="install", target="0.2.0")
        self.service.current = job
        payload = self.client.get("/api/admin/update/job").json()
        self.assertEqual(payload["action"], "install")
        self.assertEqual(payload["target"], "0.2.0")
        self.assertEqual(
            UpdateJob.model_validate(payload).model_dump(mode="json"),
            job.model_dump(mode="json"),
        )
        json.dumps(payload, ensure_ascii=False)
