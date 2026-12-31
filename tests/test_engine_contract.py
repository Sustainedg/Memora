"""Contract tests for the knowledge engine ports and in-memory stand-in."""

from __future__ import annotations

import ast
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from memora.application.ports.engine import (
    AuthorizedSearchProject,
    EngineProjectBinding,
    ProjectRegistrationSpec,
)
from memora.domain.engine import (
    EngineBindingMismatchError,
    EngineCapabilities,
    EngineDeploymentMode,
    EngineScope,
    EngineSearchHit,
    VectorStats,
)
from memora.infrastructure.engines.fake import FakeEngine

ROOT = Path(__file__).resolve().parents[1] / "backend" / "memora"


class EngineContractMixin:
    """Behaviour every knowledge engine implementation must satisfy."""

    def build_engine(self) -> FakeEngine:
        return FakeEngine()

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        import asyncio

        self.root = await asyncio.to_thread(
            lambda: Path(self._temporary.name).resolve()
        )
        self.engine = self.build_engine()
        self.owner = str(uuid4())
        self.scope = EngineScope(
            scope_id=str(uuid4()),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=self.owner,
            workspace_data_dir=str(self.root / "users" / self.owner),
        )
        self.other_scope = EngineScope(
            scope_id=str(uuid4()),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(uuid4()),
            workspace_data_dir=str(self.root / "users" / str(uuid4())),
        )
        self.shared = EngineScope(
            scope_id="shared-engine", mode=EngineDeploymentMode.SHARED
        )

    async def _project_root(self, name: str) -> Path:
        import asyncio

        path = Path(self.scope.workspace_data_dir or self.root) / name
        await asyncio.to_thread(path.mkdir, parents=True, exist_ok=True)
        return path

    async def test_capabilities_are_complete_frozen_value_objects(self) -> None:
        capabilities = self.engine.capabilities
        self.assertIsInstance(capabilities, EngineCapabilities)
        self.assertTrue(capabilities.engine_id)
        self.assertTrue(capabilities.display_name)
        self.assertIn(
            EngineDeploymentMode.ISOLATED,
            capabilities.modes,
        )
        self.assertTrue(capabilities.search_modes)
        self.assertIsInstance(capabilities.modes, frozenset)
        self.assertIsInstance(capabilities.search_modes, frozenset)
        with self.assertRaises(FrozenInstanceError):
            capabilities.engine_id = "changed"  # type: ignore[misc]
        if capabilities.supports_http_proxy:
            self.assertIsNotNone(self.engine.proxy)

    async def test_vector_stats_unknown_never_fabricates_zero(self) -> None:
        unknown = VectorStats.unknown()
        self.assertEqual(
            unknown.to_dict(),
            {"total": None, "ready": None, "pending": None, "available": False},
        )
        self.assertEqual(
            VectorStats.known(5, 2).to_dict(),
            {"total": 5, "ready": 2, "pending": 3, "available": True},
        )
        self.assertEqual(
            await self.engine.indexing.vector_stats(self.scope, None),
            VectorStats.unknown(),
        )
        self.assertEqual(
            await self.engine.indexing.vector_stats(self.scope, str(uuid4())),
            VectorStats.unknown(),
        )

    async def test_search_rejects_out_of_scope_results_entirely(self) -> None:
        root = await self._project_root("authorized")
        target = AuthorizedSearchProject(
            project_id=str(uuid4()),
            external_id=str(uuid4()),
            root_path=root,
        )
        seed = getattr(self.engine.search, "seed_hits", None)
        if seed is None:
            self.skipTest("Engine search seeding hook is implementation-specific")
        seed(
            self.scope,
            [EngineSearchHit(project_id=target.project_id, file_path="ok.md")],
        )
        hits = await self.engine.search.search(
            self.scope, [target], "query", "indexed", multi_project=True
        )
        self.assertEqual([hit.project_id for hit in hits], [target.project_id])
        seed(
            self.scope,
            [
                EngineSearchHit(project_id=target.project_id, file_path="ok.md"),
                EngineSearchHit(project_id=str(uuid4()), file_path="leak.md"),
            ],
        )
        with self.assertRaises(EngineBindingMismatchError):
            await self.engine.search.search(
                self.scope, [target], "query", "indexed", multi_project=True
            )
        seed(self.scope, [])

    async def test_registry_publish_isolates_scopes_and_rebinds_paths(self) -> None:
        first_root = await self._project_root("first")
        other_root = Path(self.other_scope.workspace_data_dir or self.root) / "other"
        import asyncio

        await asyncio.to_thread(other_root.mkdir, parents=True, exist_ok=True)
        first_id = str(uuid4())
        other_id = str(uuid4())
        await self.engine.registry.publish_projects(
            self.scope,
            [
                ProjectRegistrationSpec(
                    project_id=first_id,
                    engine_key="first",
                    root_path=first_root,
                    is_default=True,
                    state="active",
                )
            ],
        )
        await self.engine.registry.publish_projects(
            self.other_scope,
            [
                ProjectRegistrationSpec(
                    project_id=other_id,
                    engine_key="other",
                    root_path=other_root,
                    is_default=True,
                    state="active",
                )
            ],
        )
        bindings_a = await self.engine.registry.resolve_bindings(
            self.scope, {first_root, other_root}
        )
        bindings_b = await self.engine.registry.resolve_bindings(
            self.other_scope, {first_root, other_root}
        )
        self.assertEqual(set(bindings_a), {first_root})
        self.assertEqual(set(bindings_b), {other_root})
        key = self.engine.registry.normalize_path_key(first_root)
        self.assertIn(key, await self.engine.registry.registered_path_keys(self.scope))
        entries = await self.engine.registry.registered_entries_by_path_key(self.scope)
        self.assertEqual(entries.get(key), str(first_root))
        external = bindings_a[first_root].external_id
        moved = await self._project_root("moved")
        await self.engine.registry.relocate_project(self.scope, external, moved)
        rebound = await self.engine.registry.resolve_bindings(
            self.scope, {first_root, moved}
        )
        self.assertNotIn(first_root, rebound)
        self.assertEqual(rebound[moved].external_id, external)
        rows = await self.engine.registry.read_bindings(self.scope)
        self.assertTrue(rows)
        assert rows is not None
        self.assertIsInstance(rows[0], EngineProjectBinding)
        snapshot = await self.engine.registry.index_status(self.scope, external)
        self.assertIsNotNone(snapshot.to_dict())

    async def test_runtime_locks_mutual_exclusion_and_maintenance_semantics(
        self,
    ) -> None:
        runtime = self.engine.runtime
        self.assertTrue(runtime.claim_index(self.scope))
        self.assertFalse(runtime.claim_index(self.scope))
        self.assertTrue(runtime.is_index_claimed(self.scope))
        async with runtime.maintenance_session(self.scope):
            self.assertTrue(runtime.is_index_claimed(self.scope))
            self.assertFalse(runtime.claim_index(self.scope))
        runtime.release_index(self.scope)
        self.assertFalse(runtime.is_index_claimed(self.scope))

        async with runtime.maintenance_session(self.scope):
            self.assertTrue(runtime.is_index_claimed(self.scope))
            self.assertFalse(runtime.claim_index(self.scope))
        self.assertTrue(runtime.claim_index(self.scope))
        self.assertFalse(runtime.claim_install())
        runtime.release_index(self.scope)
        self.assertTrue(runtime.claim_install())
        runtime.release_install()

        runtime.enter_switch_maintenance()
        try:
            self.assertTrue(runtime.is_switch_maintenance_active())
            self.assertFalse(runtime.claim_install())
            self.assertFalse(runtime.claim_index(self.scope))
            status = await runtime.ensure_ready(self.scope)
            self.assertFalse(status.running)
            self.assertTrue(status.maintenance)
        finally:
            runtime.leave_switch_maintenance()
        self.assertFalse(runtime.is_switch_maintenance_active())

        runtime.set_pre_start_hook(lambda _scope: _false())
        refused = await runtime.ensure_ready(self.scope)
        self.assertFalse(refused.running)
        runtime.set_pre_start_hook(None)
        started = await runtime.ensure_ready(self.scope)
        self.assertTrue(started.running)
        self.assertIsNotNone(runtime.running_url(self.scope))
        await runtime.stop_all()
        self.assertFalse(runtime.is_running(self.scope))


async def _false() -> bool:
    return False


class FakeEngineContractTests(EngineContractMixin, unittest.IsolatedAsyncioTestCase):
    pass


class KnowledgeEngineHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_helpers_and_shared_scope(self) -> None:
        engine = FakeEngine()
        workspace = SimpleNamespace(
            id=str(uuid4()), owner_id=str(uuid4()), data_dir="/tmp/example"
        )
        from unittest.mock import patch

        with patch(
            "memora.infrastructure.runtime.layout.shared_engine", return_value=False
        ):
            scope = engine.scope_for_workspace(workspace)
        self.assertEqual(scope.mode, EngineDeploymentMode.ISOLATED)
        self.assertEqual(scope.scope_id, workspace.id)
        self.assertEqual(scope.owner_id, workspace.owner_id)
        shared = engine.shared_scope()
        self.assertEqual(shared.mode, EngineDeploymentMode.SHARED)
        self.assertEqual(shared.scope_id, "shared-engine")


class DomainEngineBoundaryTests(unittest.TestCase):
    def test_domain_engine_imports_no_forbidden_modules(self) -> None:
        from tests import test_architecture

        source = (ROOT / "domain" / "engine.py").read_text(encoding="utf-8")
        names = list(test_architecture.imports(source, "memora.domain"))
        self.assertTrue(names)
        self.assertEqual(
            [name for name in names if test_architecture.forbidden("domain", name)],
            [],
        )
        tree = ast.parse(source)
        self.assertFalse(
            [
                node
                for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                and any(
                    alias.name == "pathlib" or alias.name.startswith("pathlib.")
                    for alias in node.names
                )
            ]
        )

    def test_application_ports_do_not_import_concrete_engine(self) -> None:
        source = (ROOT / "application" / "ports" / "engine.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("basic_memory", source)
        self.assertNotIn("httpx", source)
        self.assertNotIn("fastapi", source)


class BasicMemoryEngineTestSupport(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import asyncio
        import json
        import sqlite3
        from contextlib import closing
        from uuid import uuid4

        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )

        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = await asyncio.to_thread(
            lambda: Path(self._temporary.name).resolve()
        )
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.first_root = self.storage.project_root("first")
        self.second_root = self.storage.project_root("second")
        self.first_root.mkdir()
        self.second_root.mkdir()
        (self.first_root / "first.md").write_text("alpha", encoding="utf-8")
        (self.second_root / "second.md").write_text("beta", encoding="utf-8")
        self.first_external = str(uuid4())
        self.second_external = str(uuid4())
        self.storage.config_file.write_text(
            json.dumps(
                {
                    "database_backend": "sqlite",
                    "projects": {
                        "first": {
                            "path": str(self.first_root),
                            "mode": "local",
                        },
                        "second": {
                            "path": str(self.second_root),
                            "mode": "local",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        with closing(sqlite3.connect(self.storage.database)) as database:
            database.execute(
                "CREATE TABLE project (id INTEGER PRIMARY KEY, external_id TEXT, path TEXT)"
            )
            database.executemany(
                "INSERT INTO project VALUES (?, ?, ?)",
                [
                    (1, self.first_external, str(self.first_root)),
                    (2, self.second_external, str(self.second_root)),
                ],
            )
            database.commit()
        self.engine = FakeEngine()
        from memora.infrastructure.engines.basic_memory.storage import (
            scope_for_storage,
        )

        self.scope = scope_for_storage(self.storage)
        self.url = "http://127.0.0.1:43000"


class BasicMemorySearchClientTests(BasicMemoryEngineTestSupport):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.search_client import (
            BasicMemorySearchClient,
        )

        self.config = BasicMemoryConfigStore(self.root)
        self.client = BasicMemorySearchClient(
            runtime=self.engine.runtime,
            registry=self.engine.registry,
            data_root=self.root,
            config=self.config,
        )

    def target(self, name: str):
        from memora.application.ports.engine import AuthorizedSearchProject

        if name == "first":
            return AuthorizedSearchProject(
                project_id=str(uuid4()),
                external_id=self.first_external,
                root_path=self.first_root,
            )
        return AuthorizedSearchProject(
            project_id=str(uuid4()),
            external_id=self.second_external,
            root_path=self.second_root,
        )

    def response(self, rows: list[dict[str, object]]):
        import httpx

        return httpx.Response(
            200,
            request=httpx.Request("QUERY", self.url),
            json={"results": rows},
        )

    async def test_single_project_search_validates_external_identity(self) -> None:
        from unittest.mock import patch

        import httpx
        from memora.domain.engine import EngineBindingMismatchError

        target = self.target("first")
        valid = self.response(
            [
                {
                    "file_path": "first.md",
                    "project_id": 1,
                    "project_external_id": self.first_external,
                }
            ]
        )
        with patch.object(httpx.AsyncClient, "request", return_value=valid) as request:
            hits = await self.client.search(
                self.scope, [target], "alpha", "indexed", multi_project=False
            )
            self.assertEqual([hit.project_id for hit in hits], [target.project_id])
            self.assertEqual([hit.file_path for hit in hits], ["first.md"])
            self.assertEqual(request.call_args.args[0], "QUERY")
            self.assertIn(
                f"/v2/projects/{self.first_external}/search/",
                request.call_args.args[1],
            )
        for bad in (
            {
                "file_path": "first.md",
                "project_external_id": str(uuid4()),
                "project_id": 1,
            },
            {
                "file_path": "first.md",
                "project_external_id": self.first_external,
                "project_id": "not-an-int",
            },
        ):
            with (
                patch.object(
                    httpx.AsyncClient, "request", return_value=self.response([bad])
                ),
                self.assertRaises(EngineBindingMismatchError),
            ):
                await self.client.search(
                    self.scope, [target], "alpha", "indexed", multi_project=False
                )

    async def test_multi_project_search_rejects_unauthorized_numbering(self) -> None:
        from unittest.mock import patch

        import httpx
        from memora.domain.engine import EngineBindingMismatchError

        first = self.target("first")
        second = self.target("second")
        rows = [
            {
                "file_path": "first.md",
                "project_id": 1,
                "project_external_id": self.first_external,
            },
            {
                "file_path": "second.md",
                "project_id": 2,
                "project_external_id": self.second_external,
            },
        ]
        with patch.object(
            httpx.AsyncClient, "request", return_value=self.response(rows)
        ) as request:
            hits = await self.client.search(
                self.scope,
                [first, second],
                "alpha",
                "hybrid",
                multi_project=True,
            )
            self.assertEqual(
                [hit.project_id for hit in hits],
                [first.project_id, second.project_id],
            )
            self.assertIn("/v2/search/", request.call_args.args[1])
            self.assertEqual(request.call_args.kwargs["json"]["project_ids"], [1, 2])
        for bad in (
            {
                "file_path": "leak.md",
                "project_id": 99,
                "project_external_id": self.first_external,
            },
            {
                "file_path": "first.md",
                "project_id": 1,
                "project_external_id": self.second_external,
            },
            {
                "file_path": "first.md",
                "project_id": True,
                "project_external_id": self.first_external,
            },
        ):
            with (
                patch.object(
                    httpx.AsyncClient, "request", return_value=self.response([bad])
                ),
                self.assertRaises(EngineBindingMismatchError),
            ):
                await self.client.search(
                    self.scope,
                    [first, second],
                    "alpha",
                    "indexed",
                    multi_project=True,
                )

    async def test_stale_root_binding_is_rejected_before_http(self) -> None:
        from unittest.mock import patch

        import httpx
        from memora.domain.engine import EngineBindingMismatchError

        target = self.target("first")
        stale = type(target)(
            project_id=target.project_id,
            external_id=str(uuid4()),
            root_path=target.root_path,
        )
        with patch.object(httpx.AsyncClient, "request") as request:
            with self.assertRaises(EngineBindingMismatchError):
                await self.client.search(
                    self.scope, [stale], "alpha", "indexed", multi_project=True
                )
            request.assert_not_called()


class BasicMemoryProxyTests(BasicMemoryEngineTestSupport):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from memora.infrastructure.engines.basic_memory.proxy_client import (
            BasicMemoryProxyClient,
        )

        self.client = BasicMemoryProxyClient(
            runtime=self.engine.runtime,
            registry=self.engine.registry,
            data_root=self.root,
        )

    async def test_forward_filters_request_headers_and_keeps_accept_query(
        self,
    ) -> None:
        from unittest.mock import patch

        import httpx

        upstream = httpx.Response(
            200,
            content=b"ok",
            headers={
                "content-type": "application/json",
                "accept-query": "GET, POST",
                "x-hidden": "no",
            },
            request=httpx.Request("GET", self.url),
        )
        with patch.object(
            httpx.AsyncClient, "request", return_value=upstream
        ) as request:
            result = await self.client.forward_project_request(
                self.scope,
                self.first_external,
                method="GET",
                path="search",
                query_params=[("q", "one")],
                headers={
                    "Authorization": "Bearer secret",
                    "Host": "evil.example",
                    "Content-Length": "99",
                    "Accept-Query": "GET, POST",
                },
                body=b"",
            )
        sent = request.call_args
        self.assertEqual(sent.args[0], "GET")
        self.assertIn(f"/v2/projects/{self.first_external}/search", sent.args[1])
        self.assertEqual(sent.kwargs["params"], [("q", "one")])
        sent_headers = {key.lower() for key in sent.kwargs["headers"]}
        self.assertNotIn("authorization", sent_headers)
        self.assertNotIn("host", sent_headers)
        self.assertNotIn("content-length", sent_headers)
        self.assertIn("accept-query", sent_headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, b"ok")
        self.assertEqual(result.media_type, "application/json")
        self.assertEqual(
            {key.lower(): value for key, value in result.headers.items()},
            {"accept-query": "GET, POST"},
        )

    async def test_closed_proxy_returns_not_found_or_forbidden(self) -> None:
        from unittest.mock import AsyncMock, patch

        from fastapi import HTTPException
        from memora.api import workspace as workspace_api
        from starlette.datastructures import Headers, QueryParams

        class Request:
            method = "GET"
            query_params = QueryParams("")
            headers = Headers({"Authorization": "Bearer secret"})

            async def body(self) -> bytes:
                return b""

        project = SimpleNamespace(id=str(uuid4()), memory_project_id=None)
        workspace = SimpleNamespace(id=str(uuid4()))
        for engine in (
            FakeEngine(with_proxy=False),
            FakeEngine(supports_http_proxy=False),
        ):
            fake_projects = SimpleNamespace(
                engine=engine,
                resolve_memory_id=AsyncMock(return_value=self.first_external),
                storage=lambda _workspace: self.storage,
            )
            with (
                patch.object(workspace_api, "projects", fake_projects),
                patch.object(workspace_api, "shared_engine", return_value=False),
                patch.object(
                    workspace_api, "switch_maintenance_active", return_value=False
                ),
                self.assertRaises(HTTPException) as caught,
            ):
                await workspace_api._proxy_project_memory(
                    workspace, project, "search", Request()
                )
            self.assertIn(caught.exception.status_code, {403, 404})

    async def test_api_proxy_filters_headers_and_preserves_accept_query(self) -> None:
        from unittest.mock import AsyncMock, patch

        from memora.api import workspace as workspace_api
        from memora.domain.engine import ProxyResponse
        from starlette.datastructures import Headers, QueryParams

        engine = FakeEngine()
        engine.proxy_response = ProxyResponse(
            status_code=200,
            content=b"payload",
            media_type="application/json",
            headers={"accept-query": "GET"},
        )

        class Request:
            method = "GET"
            query_params = QueryParams("q=one&project_id=platform")
            headers = Headers(
                {
                    "Authorization": "Bearer secret",
                    "Host": "evil.example",
                    "Content-Length": "0",
                    "Accept-Query": "GET",
                }
            )

            async def body(self) -> bytes:
                return b""

        project = SimpleNamespace(id=str(uuid4()), memory_project_id=None)
        workspace = SimpleNamespace(id=str(uuid4()))
        fake_projects = SimpleNamespace(
            engine=engine,
            resolve_memory_id=AsyncMock(return_value=self.first_external),
            storage=lambda _workspace: self.storage,
        )
        with (
            patch.object(workspace_api, "projects", fake_projects),
            patch.object(workspace_api, "shared_engine", return_value=False),
            patch.object(
                workspace_api, "switch_maintenance_active", return_value=False
            ),
        ):
            response = await workspace_api._proxy_project_memory(
                workspace, project, "search", Request()
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b"payload")
        response_headers = {
            key.lower(): value for key, value in response.headers.items()
        }
        self.assertEqual(response_headers.get("accept-query"), "GET")
        self.assertNotIn("x-hidden", response_headers)
        call = engine.proxy_calls[0]
        self.assertEqual(call["query_params"], [("q", "one")])
        sent_headers = {key.lower() for key in call["headers"]}
        self.assertNotIn("authorization", sent_headers)
        self.assertNotIn("host", sent_headers)
        self.assertNotIn("content-length", sent_headers)
        self.assertIn("accept-query", sent_headers)

    async def test_proxy_rejects_shared_mode_and_non_uuid_external_id(self) -> None:
        from unittest.mock import patch

        import httpx
        from memora.domain.engine import EngineUnsupportedCapabilityError

        shared_scope = EngineScope(
            scope_id="shared-engine", mode=EngineDeploymentMode.SHARED
        )
        with (
            patch.object(httpx.AsyncClient, "request") as request,
            self.assertRaises(EngineUnsupportedCapabilityError),
        ):
            await self.client.forward_project_request(
                shared_scope,
                self.first_external,
                method="GET",
                path="search",
                query_params=[],
                headers={},
                body=b"",
            )
        request.assert_not_called()
        with (
            patch.object(httpx.AsyncClient, "request") as request,
            self.assertRaises(ValueError),
        ):
            await self.client.forward_project_request(
                self.scope,
                "../escape",
                method="GET",
                path="search",
                query_params=[],
                headers={},
                body=b"",
            )
        request.assert_not_called()


class BasicMemoryVectorStatsTests(BasicMemoryEngineTestSupport):
    async def test_missing_mapping_or_unreadable_database_is_unknown(self) -> None:
        from memora.domain.engine import VectorStats
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.indexing_adapter import (
            BasicMemoryIndexingAdapter,
        )

        adapter = BasicMemoryIndexingAdapter(
            self.engine.runtime,
            BasicMemoryConfigStore(self.root),
            data_root=self.root,
        )
        self.assertEqual(
            await adapter.vector_stats(self.scope, None), VectorStats.unknown()
        )
        self.storage.database.write_bytes(b"not a sqlite database")
        stats = await adapter.vector_stats(self.scope, self.first_external)
        self.assertEqual(stats, VectorStats.unknown())
        self.assertFalse(stats.available)
        self.assertIsNone(stats.total)


class IndexedSearchErrorMappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_binding_mismatch_maps_to_registry_unavailable(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from memora.application.projects import ProjectRegistryUnavailable
        from memora.application.search import indexed_search
        from memora.domain.engine import EngineBindingMismatchError

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project_root = root / "project"
        project_root.mkdir()
        workspace = SimpleNamespace(
            id=str(uuid4()), owner_id=str(uuid4()), data_dir=str(root)
        )
        project = SimpleNamespace(id=str(uuid4()), memory_project_id=str(uuid4()))
        engine = FakeEngine()
        scope = engine.scope_for_workspace(workspace)
        engine.search.seed_error(
            scope, EngineBindingMismatchError("Search result identity mismatch")
        )
        registry = SimpleNamespace(
            engine=engine,
            storage=lambda _ws: None,
            project_root=AsyncMock(return_value=project_root),
            user_storage=lambda _ws: None,
        )
        with (
            self.assertLogs("memora.application.search", level="WARNING"),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await indexed_search(
                registry,
                workspace,
                [project],
                "secretquery",
                "indexed",
                scoped=True,
            )


class BasicMemoryRegistryPortContractTests(BasicMemoryEngineTestSupport):
    def registry(self):
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )

        config = BasicMemoryConfigStore(self.root)
        return BasicMemoryRegistryClient(
            config, runtime=self.engine.runtime, data_root=self.root
        )

    async def test_isolated_publish_isolates_unauthorized_entries(self) -> None:
        import json
        from uuid import uuid4

        from memora.application.ports.engine import ProjectRegistrationSpec

        outsider = self.root / "outside"
        outsider.mkdir(exist_ok=True)
        self.storage.config_file.write_text(
            json.dumps(
                {
                    "projects": {
                        "rogue": {"path": str(outsider), "mode": "local"},
                    },
                    "default_project": "rogue",
                }
            ),
            encoding="utf-8",
        )
        registry = self.registry()
        project_id = str(uuid4())
        await registry.publish_projects(
            self.scope,
            [
                ProjectRegistrationSpec(
                    project_id=project_id,
                    engine_key="p_published",
                    root_path=self.first_root,
                    is_default=True,
                    state="active",
                ),
                ProjectRegistrationSpec(
                    project_id=str(uuid4()),
                    engine_key="p_archived",
                    root_path=self.second_root,
                    is_default=False,
                    state="deleted",
                ),
            ],
        )
        config = json.loads(self.storage.config_file.read_text("utf-8"))
        self.assertEqual(
            config["projects"],
            {
                "p_published": {
                    "path": str(self.first_root.resolve()),
                    "mode": "local",
                }
            },
        )
        self.assertNotIn("rogue", config["projects"])
        self.assertIn("rogue", config["memora_isolated_projects"])
        self.assertEqual(config["default_project"], "p_published")

    async def test_empty_isolated_publish_uses_placeholder(self) -> None:
        import json

        registry = self.registry()
        await registry.publish_projects(self.scope, [])
        config = json.loads(self.storage.config_file.read_text("utf-8"))
        self.assertEqual(
            config["projects"],
            {
                "memora-placeholder": {
                    "path": str(self.storage.placeholder_dir.resolve()),
                    "mode": "local",
                }
            },
        )
        self.assertEqual(config["default_project"], "memora-placeholder")

    async def test_shared_publish_uses_shared_scope_and_main(self) -> None:
        import asyncio
        from uuid import uuid4

        from memora.application.ports.engine import ProjectRegistrationSpec
        from memora.domain.engine import EngineScope
        from memora.infrastructure.project_storage import (
            SharedEngineStorage,
            ensure_shared_layout,
        )
        from memora.infrastructure.runtime.layout import shared_name

        root = self.root / "shared-root"
        await asyncio.to_thread(root.mkdir, exist_ok=True)
        shared = SharedEngineStorage.for_root(root)
        await asyncio.to_thread(ensure_shared_layout, shared)
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )

        config_store = BasicMemoryConfigStore(root)
        registry = BasicMemoryRegistryClient(
            config_store, runtime=self.engine.runtime, data_root=root
        )
        scope = EngineScope(scope_id="shared-engine", mode="shared")
        first_id = str(uuid4())
        second_id = str(uuid4())
        first_dir = self.root / "shared-one"
        second_dir = self.root / "shared-two"
        first_dir.mkdir()
        second_dir.mkdir()
        await registry.publish_projects(
            scope,
            [
                ProjectRegistrationSpec(
                    first_id,
                    shared_name(first_id),
                    first_dir,
                    True,
                    "active",
                ),
                ProjectRegistrationSpec(
                    second_id,
                    shared_name(second_id),
                    second_dir,
                    False,
                    "active",
                ),
            ],
            reset=True,
        )
        config = await config_store.read_raw_config(scope)
        projects = config["projects"]
        self.assertEqual(
            set(projects),
            {"main", shared_name(first_id), shared_name(second_id)},
        )
        self.assertEqual(Path(projects["main"]["path"]), shared.main_root.resolve())
        self.assertEqual(config["default_project"], "main")

    async def test_relocate_project_patches_upstream_path(self) -> None:
        from unittest.mock import patch
        from uuid import uuid4

        import httpx
        from memora.infrastructure.engines.basic_memory import dialect

        registry = self.registry()
        await self.engine.runtime.ensure_ready(self.scope)
        url = self.engine.runtime.running_url(self.scope)
        target = self.root / "moved-target"
        target.mkdir()
        response = httpx.Response(200, request=httpx.Request("PATCH", url or ""))
        with patch.object(httpx.AsyncClient, "patch", return_value=response) as request:
            await registry.relocate_project(self.scope, self.first_external, target)
        self.assertEqual(
            request.call_args.args[0],
            dialect.patch_project_url(url, self.first_external),
        )
        self.assertEqual(request.call_args.kwargs["json"], {"path": str(target)})
        self.assertIsNotNone(uuid4())

    async def test_index_status_normalizes_and_maps_errors(self) -> None:
        from unittest.mock import patch

        import httpx
        from memora.domain.engine import EngineScope, EngineUnavailableError

        registry = self.registry()
        await self.engine.runtime.ensure_ready(self.scope)
        payload = {
            "total_files": 1,
            "readiness": {
                "files_on_disk": 1,
                "phase": "idle",
                "last_indexed_at": "2026-01-01T00:00:00+00:00",
                "stages": [
                    {"name": "files", "phase": "idle", "pending": 0, "total": 1}
                ],
            },
            "observed_files": [{"path": "first.md", "checksum": "abc", "size": 3}],
        }
        response = httpx.Response(
            200,
            request=httpx.Request("GET", "http://localhost"),
            json=payload,
        )
        with patch.object(httpx.AsyncClient, "get", return_value=response):
            snapshot = await registry.index_status(self.scope, self.first_external)
        self.assertEqual(snapshot.total_files, 1)
        self.assertEqual(snapshot.files_on_disk, 1)
        self.assertEqual(snapshot.phase, "idle")
        self.assertEqual(
            snapshot.stages["files"],
            {"phase": "idle", "pending": 0, "total": 1},
        )
        self.assertEqual(
            snapshot.observed_files["first.md"],
            {"checksum": "abc", "size": 3},
        )
        invalid = httpx.Response(
            200,
            request=httpx.Request("GET", "http://localhost"),
            json={"readiness": None, "observed_files": []},
        )
        with (
            patch.object(httpx.AsyncClient, "get", return_value=invalid),
            self.assertRaises(EngineUnavailableError),
        ):
            await registry.index_status(self.scope, self.first_external)
        with (
            patch.object(
                httpx.AsyncClient,
                "get",
                side_effect=httpx.ConnectError("offline"),
            ),
            self.assertRaises(EngineUnavailableError),
        ):
            await registry.index_status(self.scope, self.first_external)
        not_running = EngineScope(
            scope_id=str(uuid4()),
            mode="isolated",
            owner_id=self.storage.owner_id,
            workspace_data_dir=str(self.storage.home),
        )
        with self.assertRaises(EngineUnavailableError):
            await registry.index_status(not_running, self.first_external)


class BasicMemoryConfigPortContractTests(BasicMemoryEngineTestSupport):
    def store(self):
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )

        return BasicMemoryConfigStore(self.root)

    async def test_validate_settings_rejects_unknown_and_out_of_range(self) -> None:
        store = self.store()
        with self.assertRaises(ValueError):
            store.validate_settings({"unknown_setting": 1})
        with self.assertRaises(ValueError):
            store.validate_settings({"semantic_embedding_batch_size": 0})
        with self.assertRaises(ValueError):
            store.validate_settings({"semantic_embedding_batch_size": 1.5})
        self.assertEqual(
            store.validate_settings({"index_delay": 10}), {"index_delay": 10}
        )
        schema = store.setting_schema()
        self.assertIn("defaults", schema)
        self.assertIn("bounds", schema)
        self.assertIn("choices", schema)

    async def test_api_base_change_without_new_api_key_is_rejected(self) -> None:
        import json

        from memora.domain.engine import (
            EmbeddingProbeConfig,
            EngineSettingsInvalidError,
        )

        store = self.store()
        self.storage.config_file.write_text(
            json.dumps(
                {
                    "semantic_embedding_api_key": "saved-secret",
                    "semantic_embedding_api_base": "http://old.example/v1",
                    "semantic_embedding_provider": "openai",
                    "semantic_embedding_model": "old-model",
                }
            ),
            encoding="utf-8",
        )
        current = await store.read_raw_config(self.scope)
        with self.assertRaises(EngineSettingsInvalidError):
            store.resolve_embedding_probe(
                current,
                {"semantic_embedding_api_base": "http://new.example/v1"},
                (),
            )
        probe = store.resolve_embedding_probe(
            current,
            {
                "semantic_embedding_api_base": "http://new.example/v1",
                "semantic_embedding_api_key": "new-secret",
                "semantic_embedding_dimensions": 512,
            },
            (),
        )
        self.assertEqual(
            probe,
            EmbeddingProbeConfig(
                provider="openai",
                model="old-model",
                api_key="new-secret",
                api_base="http://new.example/v1",
                dimensions=512,
            ),
        )

    async def test_requires_vector_rebuild_rules(self) -> None:
        store = self.store()
        current = {"database_backend": "sqlite"}
        self.assertTrue(
            await store.requires_vector_rebuild(
                self.scope, current, {"semantic_embedding_model": "new"}
            )
        )
        self.assertFalse(
            await store.requires_vector_rebuild(
                self.scope, current, {"index_delay": 10}
            )
        )
        self.assertTrue(
            await store.requires_vector_rebuild(
                self.scope,
                {"database_backend": "postgres"},
                {"semantic_embedding_model": "new"},
            )
        )
        from uuid import uuid4

        from memora.infrastructure.engines.basic_memory.storage import (
            scope_for_storage,
        )
        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )

        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        empty_scope = scope_for_storage(storage)
        self.assertFalse(
            await store.requires_vector_rebuild(
                empty_scope, current, {"semantic_embedding_model": "new"}
            )
        )

    async def test_initial_wizard_values_map_each_preset(self) -> None:
        store = self.store()
        zh = store.initial_wizard_values(
            "zh",
            embedding_model=None,
            dimensions=None,
            api_base=None,
            api_key=None,
            rerank=True,
        )
        self.assertEqual(zh["semantic_embedding_provider"], "fastembed")
        self.assertEqual(zh["semantic_embedding_model"], "BAAI/bge-small-zh-v1.5")
        self.assertEqual(zh["semantic_embedding_dimensions"], 512)
        self.assertTrue(zh["reranker_enabled"])
        self.assertNotIn("semantic_embedding_api_key", zh)
        openai = store.initial_wizard_values(
            "openai",
            embedding_model=None,
            dimensions=None,
            api_base="https://api.example/v1",
            api_key="secret-key",
            rerank=False,
        )
        self.assertEqual(openai["semantic_embedding_provider"], "openai")
        self.assertEqual(openai["semantic_embedding_model"], "text-embedding-3-small")
        self.assertEqual(openai["semantic_embedding_dimensions"], 1536)
        self.assertEqual(
            openai["semantic_embedding_api_base"], "https://api.example/v1"
        )
        self.assertEqual(openai["semantic_embedding_api_key"], "secret-key")
        custom = store.initial_wizard_values(
            "custom",
            embedding_model="custom-model",
            dimensions=768,
            api_base="http://local/v1",
            api_key="key",
            rerank=False,
        )
        self.assertEqual(custom["semantic_embedding_provider"], "openai")
        self.assertEqual(custom["semantic_embedding_model"], "custom-model")
        self.assertEqual(custom["semantic_embedding_dimensions"], 768)

    async def test_settings_views_and_update_round_trip(self) -> None:
        store = self.store()
        await store.update_settings(self.scope, {"index_delay": 222})
        raw = await store.read_raw_config(self.scope)
        self.assertEqual(raw["index_delay"], 222)
        view = await store.read_settings_view(self.scope)
        self.assertEqual(view["index_delay"], 222)
        self.assertIn("schema", view)
        self.assertEqual(set(view["schema"]), set(view["editable_settings"]))
        embedding = await store.read_embedding_view(self.scope)
        self.assertFalse(embedding["configured"])
        self.assertFalse(embedding["key_saved"])


class FakeProjectServiceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import asyncio
        from unittest.mock import patch
        from uuid import uuid4

        from memora.application.projects import ProjectService
        from memora.infrastructure.db.models import Base, Workspace
        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = await asyncio.to_thread(
            lambda: Path(self._temporary.name).resolve()
        )
        self.owner = str(uuid4())
        self.workspace_id = str(uuid4())
        self.storage = UserStorage.for_owner(self.root, self.owner)
        ensure_user_layout(self.storage)
        self.db = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(self.db.dispose)
        async with self.db.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.db, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(
                Workspace(
                    id=self.workspace_id,
                    owner_id=self.owner,
                    data_dir=str(self.storage.home),
                )
            )
            await session.commit()
        self.engine = FakeEngine().as_knowledge_engine()
        self.service = ProjectService(self.sessions, self.root, engine=self.engine)
        self.assertIs(self.service.engine, self.engine)
        patcher = patch("memora.application.projects.shared_engine", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def workspace(self):
        from memora.infrastructure.db.models import Workspace

        async with self.sessions() as session:
            return await session.get(Workspace, self.workspace_id)

    async def test_create_rename_archive_restore_through_fake_engine(self) -> None:
        import asyncio
        from uuid import uuid4

        workspace = await self.workspace()
        first = await self.service.create(
            workspace, "第一项目", request_id=str(uuid4())
        )
        second = await self.service.create(
            workspace, "第二项目", request_id=str(uuid4())
        )
        self.assertTrue(first.is_default)
        self.assertTrue(await asyncio.to_thread(lambda: Path(first.root_path).is_dir()))
        self.assertTrue(await self.service.synchronize(workspace))
        first = await self.service.get_active(workspace, first.id)
        second = await self.service.get_active(workspace, second.id)
        self.assertTrue(first.memory_project_id)
        self.assertTrue(second.memory_project_id)
        scope = self.engine.scope_for_workspace(workspace)
        bindings = await self.engine.registry.resolve_bindings(
            scope, {Path(first.root_path), Path(second.root_path)}
        )
        self.assertEqual(len(bindings), 2)
        renamed = await self.service.rename(
            workspace,
            second.id,
            "第二项目改名",
            move_directory=False,
            expected_version=0,
            request_id=str(uuid4()),
        )
        self.assertEqual(renamed.name, "第二项目改名")
        self.assertEqual(renamed.revision, 1)
        await self.service.delete(workspace, second.id)
        active_ids = {item.id for item in await self.service.list_active(workspace)}
        self.assertNotIn(second.id, active_ids)
        self.assertNotIn(
            Path(second.root_path),
            await self.engine.registry.resolve_bindings(
                scope, {Path(second.root_path)}
            ),
        )
        restored = await self.service.restore(workspace, second.id)
        self.assertEqual(restored.state, "active")
        self.assertIn(
            Path(second.root_path),
            await self.engine.registry.resolve_bindings(
                scope, {Path(second.root_path)}
            ),
        )

    async def test_offline_reassociation_uses_fake_engine(self) -> None:
        import asyncio
        from uuid import uuid4

        workspace = await self.workspace()
        project = await self.service.create(
            workspace, "原项目", request_id=str(uuid4())
        )
        self.assertTrue(await self.service.synchronize(workspace))
        project = await self.service.get_active(workspace, project.id)
        external = project.memory_project_id
        self.assertTrue(external)
        source_name = project.directory_name or ""
        source_root = self.storage.project_root(source_name)
        candidate_name = "外部改名目录"
        candidate_root = self.storage.project_root(candidate_name)
        await asyncio.to_thread(source_root.rename, candidate_root)
        candidates = await self.service.reassociation_candidates(workspace, project.id)
        self.assertEqual([item["name"] for item in candidates], [candidate_name])
        reassociated = await self.service.reassociate(
            workspace,
            project.id,
            candidates[0]["candidate_id"],
            expected_version=project.revision,
            request_id=str(uuid4()),
        )
        self.assertEqual(reassociated.directory_name, candidate_name)
        self.assertEqual(reassociated.memory_project_id, external)
        scope = self.engine.scope_for_workspace(workspace)
        rebound = await self.engine.registry.resolve_bindings(scope, {candidate_root})
        self.assertEqual(rebound[candidate_root].external_id, external)


class RuntimeStateSharingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import asyncio
        from uuid import uuid4

        from memora.infrastructure.engines.basic_memory import runtime as runtime_module
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            bind_runtime,
        )
        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )

        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = await asyncio.to_thread(
            lambda: Path(self._temporary.name).resolve()
        )
        self._old_runtime = runtime_module._DEFAULT_RUNTIME
        bind_runtime(BasicMemoryRuntime(self.root))
        self.addCleanup(
            lambda: setattr(runtime_module, "_DEFAULT_RUNTIME", self._old_runtime)
        )
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.scope = EngineScope(
            scope_id=str(uuid4()),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=self.storage.owner_id,
            workspace_data_dir=str(self.storage.home),
        )

    async def test_switch_maintenance_is_shared_between_manager_and_engine(self):
        from memora import manager
        from memora.infrastructure.engines.basic_memory.runtime import (
            default_runtime,
        )

        runtime = default_runtime()
        manager.leave_switch_maintenance()
        self.addCleanup(manager.leave_switch_maintenance)
        manager.enter_switch_maintenance()
        self.assertTrue(runtime.is_switch_maintenance_active())
        self.assertFalse(runtime.claim_index(self.scope))
        status = await runtime.ensure_ready(self.scope)
        self.assertFalse(status.running)
        self.assertTrue(status.maintenance)
        manager.leave_switch_maintenance()
        self.assertFalse(runtime.is_switch_maintenance_active())

    async def test_index_claim_and_install_platform_locks_are_mutually_exclusive(self):
        from memora import manager
        from memora.infrastructure.engines.basic_memory.runtime import (
            default_runtime,
        )

        runtime = default_runtime()
        manager.leave_switch_maintenance()
        if manager.claim_install():
            manager.release_install()
        if manager.claim_platform_update():
            manager.release_platform_update()
        manager.release_index(self.scope)
        self.addCleanup(manager.release_index, self.scope)
        self.addCleanup(manager.leave_switch_maintenance)
        self.assertTrue(runtime.claim_index(self.scope))
        self.assertFalse(manager.claim_install())
        self.assertFalse(manager.claim_platform_update())
        runtime.release_index(self.scope)
        self.assertTrue(manager.claim_install())
        try:
            self.assertFalse(runtime.claim_index(self.scope))
            self.assertFalse(manager.claim_platform_update())
        finally:
            manager.release_install()
        self.assertTrue(manager.claim_platform_update())
        try:
            self.assertFalse(runtime.claim_index(self.scope))
        finally:
            manager.release_platform_update()

    async def test_manager_stop_workspace_apis_stops_runtime_process_table(self):
        from memora import manager
        from memora.infrastructure.engines.basic_memory.runtime import (
            default_runtime,
        )

        runtime = default_runtime()
        key = self.storage.engine_start_dir

        class Process:
            returncode = None

            def terminate(self) -> None:
                self.returncode = -15

            async def wait(self) -> int:
                return self.returncode or -15

            def kill(self) -> None:
                self.returncode = -9

        process = Process()
        runtime._api_processes[key] = process  # type: ignore[assignment]
        runtime._ports[key] = 45678
        try:
            self.assertTrue(runtime.is_running(self.scope))
            await manager.stop_workspace_apis()
            self.assertFalse(runtime.is_running(self.scope))
            self.assertNotIn(key, runtime._api_processes)
            self.assertNotIn(key, runtime._ports)
            self.assertEqual(process.returncode, -15)
        finally:
            runtime._api_processes.pop(key, None)
            runtime._ports.pop(key, None)

    async def test_independent_runtime_instances_do_not_share_state(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
        )

        first = BasicMemoryRuntime(self.root)
        second = BasicMemoryRuntime(self.root)
        self.assertTrue(first.claim_index(self.scope))
        self.assertTrue(second.claim_index(self.scope))
        first.enter_switch_maintenance()
        self.assertTrue(first.is_switch_maintenance_active())
        self.assertFalse(second.is_switch_maintenance_active())
        second.release_index(self.scope)
        self.assertTrue(second.claim_install())
        second.release_install()
        self.assertFalse(second.is_index_claimed(self.scope))
        self.assertTrue(first.is_index_claimed(self.scope))

    async def test_indexing_adapter_maps_damaged_pointer_and_missing_python(self):
        import asyncio

        from memora.domain.engine import (
            EmbeddingProbeConfig,
            EngineUnavailableError,
        )
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.indexing_adapter import (
            BasicMemoryIndexingAdapter,
        )
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
        )
        from memora.infrastructure.project_storage import RuntimeEnvironments

        runtime = BasicMemoryRuntime(self.root)
        adapter = BasicMemoryIndexingAdapter(
            runtime, BasicMemoryConfigStore(self.root), data_root=self.root
        )
        probe = EmbeddingProbeConfig(
            provider="fastembed", model="BAAI/bge-small-en-v1.5"
        )
        with self.assertRaises(EngineUnavailableError):
            await adapter.check_embedding(self.scope, probe)
        layout = RuntimeEnvironments.for_root(self.root)
        await asyncio.to_thread(layout.pointer_file.write_text, "{", encoding="utf-8")
        with self.assertRaises(EngineUnavailableError):
            await adapter.check_embedding(self.scope, probe)
        with self.assertRaises(EngineUnavailableError):
            await adapter.reindex_project(self.scope, "main", full=False)


class EngineBoundaryRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_storage_for_scope_rejects_workspace_outside_data_root(self) -> None:
        import asyncio
        from uuid import uuid4

        from memora.infrastructure.engines.basic_memory.storage import (
            storage_for_scope,
        )
        from memora.infrastructure.project_storage import StoragePathViolation

        with (
            tempfile.TemporaryDirectory() as root_dir,
            tempfile.TemporaryDirectory() as other_dir,
        ):
            data_root = await asyncio.to_thread(lambda: Path(root_dir).resolve())
            escaped_root = await asyncio.to_thread(lambda: Path(other_dir).resolve())
            owner_id = str(uuid4())
            escaped_scope = EngineScope(
                scope_id=str(uuid4()),
                mode=EngineDeploymentMode.ISOLATED,
                owner_id=owner_id,
                workspace_data_dir=str(escaped_root / "users" / owner_id),
            )
            with self.assertRaises(StoragePathViolation):
                storage_for_scope(escaped_scope, data_root)

    async def test_registry_client_reads_db_inspector_directly_without_views(
        self,
    ) -> None:
        import asyncio
        import json
        import sqlite3
        from contextlib import closing
        from unittest.mock import patch
        from uuid import uuid4

        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )
        from memora.infrastructure.engines.basic_memory.storage import (
            scope_for_storage,
        )
        from memora.infrastructure.notes import views
        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = await asyncio.to_thread(lambda: Path(tmp).resolve())
            storage = UserStorage.for_owner(root, str(uuid4()))
            ensure_user_layout(storage)
            project_root = storage.project_root("direct")
            project_root.mkdir()
            external_id = str(uuid4())
            storage.config_file.write_text(
                json.dumps({"database_backend": "sqlite"}), encoding="utf-8"
            )
            with closing(sqlite3.connect(storage.database)) as database:
                database.execute(
                    "CREATE TABLE project "
                    "(id INTEGER PRIMARY KEY, external_id TEXT, path TEXT)"
                )
                database.execute(
                    "INSERT INTO project VALUES (?, ?, ?)",
                    (1, external_id, str(project_root)),
                )
                database.commit()
            client = BasicMemoryRegistryClient(
                BasicMemoryConfigStore(root), data_root=root
            )
            with patch.object(
                views,
                "read_project_registry",
                side_effect=AssertionError("views shim must not be called"),
            ):
                bindings = await client.read_bindings(scope_for_storage(storage))
            self.assertIsNotNone(bindings)
            assert bindings is not None
            self.assertEqual([item.external_id for item in bindings], [external_id])

    async def test_fake_as_knowledge_engine_honors_shared_mode_getter(self) -> None:
        from uuid import uuid4

        workspace = SimpleNamespace(
            id=str(uuid4()), owner_id=str(uuid4()), data_dir="/tmp/example"
        )
        shared_fake = FakeEngine(shared_mode_getter=lambda: True).as_knowledge_engine()
        self.assertEqual(
            shared_fake.scope_for_workspace(workspace).mode,
            EngineDeploymentMode.SHARED,
        )
        isolated_fake = FakeEngine(
            shared_mode_getter=lambda: False
        ).as_knowledge_engine()
        self.assertEqual(
            isolated_fake.scope_for_workspace(workspace).mode,
            EngineDeploymentMode.ISOLATED,
        )


class ProjectServiceEngineContractTests(unittest.TestCase):
    def test_engine_type_hints_are_tightened_to_knowledge_engine(self) -> None:
        from inspect import getattr_static
        from typing import get_type_hints

        from memora.application.ports.engine import KnowledgeEngine
        from memora.application.projects import ProjectService

        init_hints = get_type_hints(ProjectService.__init__)
        self.assertEqual(init_hints["engine"], KnowledgeEngine | None)
        descriptor = getattr_static(ProjectService, "engine")
        if not isinstance(descriptor, property) or descriptor.fget is None:
            self.fail("ProjectService.engine must be a readable property")
        engine_hints = get_type_hints(descriptor.fget)
        self.assertIs(engine_hints["return"], KnowledgeEngine)
        self.assertIs(get_type_hints(ProjectService._scope)["return"], EngineScope)
        self.assertIs(
            get_type_hints(ProjectService._scope_for_storage)["return"], EngineScope
        )

    def test_default_engine_assembly_and_explicit_injection(self) -> None:
        from unittest.mock import patch

        from memora.application.ports.engine import KnowledgeEngine
        from memora.application.projects import ProjectService
        from sqlalchemy.ext.asyncio import async_sessionmaker

        sessions = async_sessionmaker()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sentinel = FakeEngine().as_knowledge_engine()
            with patch(
                "memora.infrastructure.engines.factory.default_engine",
                return_value=sentinel,
            ) as factory:
                assembled = ProjectService(sessions, root)
            factory.assert_called_once_with(root)
            self.assertIs(assembled.engine, sentinel)
            self.assertIsInstance(assembled.engine, KnowledgeEngine)

            custom = FakeEngine().as_knowledge_engine()
            injected = ProjectService(sessions, root, engine=custom)
            self.assertIs(injected.engine, custom)
            self.assertIsInstance(injected.engine, KnowledgeEngine)
            self.assertIsNot(assembled._instance, injected._instance)
            self.assertIsNot(assembled._locks, injected._locks)
            self.assertIsNot(assembled._project_locks, injected._project_locks)


if __name__ == "__main__":
    unittest.main()
