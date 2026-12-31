"""Check static import boundaries, including local and relative imports."""

import ast
import unittest
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "backend" / "memora"

# Only the explicit storage objects may name these segments.
MANAGED_SEGMENTS = {
    "basic-memory",
    "config",
    "empty",
    "history",
    "engine-provision.json",
    "logs",
    "memory.db",
    "memora",
    "notes",
    "pip-cache",
    "project",
    "projects",
    "runtime",
    "shared-engine",
    "users",
    "vector-job.json",
}

PATH_OWNER = ROOT / "infrastructure" / "project_storage.py"

# Published historical revisions keep the literals they were shipped with.
EXEMPT_FILES = {
    ROOT / "migrations" / "versions" / "0001_baseline.py",
    ROOT / "migrations" / "versions" / "0003_projects.py",
}


def imports(source: str, package: str):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                yield f"{base}.{alias.name}"


def forbidden(layer: str, name: str) -> bool:
    if layer == "domain":
        if name.startswith(ROOT.name + "."):
            return name.split(".")[1] != "domain"
        return name.split(".")[0] in {
            "fastapi",
            "starlette",
            "sqlalchemy",
            "alembic",
            "httpx",
            "basic_memory",
            "os",
            "pathlib",
            "shutil",
            "subprocess",
            "sqlite3",
        }
    return (
        name.split(".")[0] == "fastapi"
        or name.startswith((f"{ROOT.name}.api.", f"{ROOT.name}.app."))
        or name in {f"{ROOT.name}.api", f"{ROOT.name}.app"}
    )


def path_concatenations(source: str) -> list[tuple[int, str]]:
    """Return `parent / "managed-segment"` style path joins outside the owner."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if (
                isinstance(node.right, ast.Constant)
                and node.right.value in MANAGED_SEGMENTS
            ):
                found.append((node.lineno, ast.unparse(node)))
        elif isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if name in {"os.path.join", "Path.joinpath"} and any(
                isinstance(argument, ast.Constant)
                and argument.value in MANAGED_SEGMENTS
                for argument in node.args
            ):
                found.append((node.lineno, ast.unparse(node)))
    return sorted(found)


# Engine interface boundary rules. Only the application composition root
# (app.py / infrastructure.engines.factory) may assemble a concrete engine.
ENGINE_IMPLEMENTATION_PACKAGES = (
    "memora.infrastructure.engines.basic_memory",
    "memora.infrastructure.engines.fake",
)
ENGINE_FORBIDDEN_APPLICATION_ROOTS = {
    "memora.manager",
    "memora.infrastructure.config",
    "memora.infrastructure.runtime.registry",
    "memora.infrastructure.notes.views",
    "memora.infrastructure.notes.adapter",
    "httpx",
    "sqlite3",
    "asyncpg",
    "basic_memory",
}
# First-round exemptions with explicit single-line reasons. API has none.
APPLICATION_IMPORT_EXEMPTIONS: dict[Path, frozenset[str] | None] = {
    # C1 engine preflight is out of first-round scope.
    Path("application/engine_preflight.py"): None,
    # C2 controlled switch is out of first-round scope.
    Path("application/engine_switch.py"): None,
    # C2 recovery point handling is out of first-round scope.
    Path("application/engine_recovery.py"): None,
    # C2 installation job orchestration is out of first-round scope.
    Path("application/installations.py"): None,
    # Platform self-upgrade coordination lock is out of first-round scope.
    Path("application/updates.py"): None,
    # Only asyncpg is allowed here for first-run platform PostgreSQL setup.
    Path("application/initialization.py"): frozenset({"asyncpg"}),
}


def _matches_root(name: str, root: str) -> bool:
    return name == root or name.startswith(root + ".")


def engine_interface_violation(layer: str, relative: Path, name: str) -> str | None:
    if layer == "domain":
        if name.startswith(ROOT.name + ".") and name.split(".")[1] != "domain":
            return "domain imports another platform layer"
        if name.split(".")[0] in {
            "fastapi",
            "starlette",
            "sqlalchemy",
            "alembic",
            "httpx",
            "basic_memory",
            "os",
            "pathlib",
            "shutil",
            "subprocess",
            "sqlite3",
        }:
            return "domain imports a forbidden platform/engine/framework module"
    if layer not in {"domain", "application", "api"}:
        return None
    if any(_matches_root(name, prefix) for prefix in ENGINE_IMPLEMENTATION_PACKAGES):
        return "only app.py/factory.py may assemble a concrete engine"
    if layer not in {"application", "api"}:
        return None
    if layer == "application" and relative in APPLICATION_IMPORT_EXEMPTIONS:
        allowed = APPLICATION_IMPORT_EXEMPTIONS[relative]
        if allowed is None:
            return None
        if any(_matches_root(name, root) for root in allowed):
            return None
    for root in ENGINE_FORBIDDEN_APPLICATION_ROOTS:
        if _matches_root(name, root):
            return f"{layer} imports forbidden boundary module {root}"
    return None


class ArchitectureTests(unittest.TestCase):
    def test_layer_dependencies(self):
        for layer in ("domain", "application"):
            files = list((ROOT / layer).rglob("*.py"))
            self.assertTrue(files, layer)
            for path in files:
                package = ".".join(path.parent.relative_to(ROOT.parent).parts)
                with self.subTest(path=path.relative_to(ROOT)):
                    names = imports(path.read_text(encoding="utf-8"), package)
                    self.assertEqual([n for n in names if forbidden(layer, n)], [])

    def test_paths_are_built_only_by_storage_objects(self):
        for path in sorted(ROOT.rglob("*.py")):
            if path == PATH_OWNER or path in EXEMPT_FILES:
                continue
            with self.subTest(path=path.relative_to(ROOT)):
                found = path_concatenations(path.read_text(encoding="utf-8"))
                self.assertEqual(found, [])

    def test_path_guard_detects_scattered_concatenation(self):
        source = """
from pathlib import Path
home = Path(root) / "users" / owner
database = home / "memory.db"
label = record["notes"]
note = home / "weekly.md"
other = home / "notes"
joined = os.path.join(root, "shared-engine")
"""
        self.assertEqual(
            [line for line, _ in path_concatenations(source)], [3, 4, 7, 8]
        )
        self.assertEqual(path_concatenations('label = record["notes"]'), [])

    def test_guard_detects_aliases_and_nested_imports(self):
        source = """
from .. import api as routes
def read():
    import sqlalchemy as db
    from .projects import normalize
"""
        names = list(imports(source, "memora.domain"))
        self.assertEqual([forbidden("domain", n) for n in names], [True, True, False])
        self.assertTrue(forbidden("application", names[0]))

    def test_engine_interface_boundaries(self):
        for layer in ("domain", "application", "api"):
            files = sorted((ROOT / layer).rglob("*.py"))
            self.assertTrue(files, layer)
            for path in files:
                package = ".".join(path.parent.relative_to(ROOT.parent).parts)
                relative = path.relative_to(ROOT)
                with self.subTest(path=relative):
                    violations = [
                        (name, reason)
                        for name in imports(path.read_text(encoding="utf-8"), package)
                        if (reason := engine_interface_violation(layer, relative, name))
                    ]
                    self.assertEqual(violations, [])

    def test_engine_boundary_guard_detects_aliases_and_nested_imports(self):
        source = """
from memora import manager as m
def read():
    import httpx as client
    from memora.infrastructure.config import workspace_configs
    from memora.infrastructure.runtime.registry import sync_registry
    from memora.infrastructure.notes.views import read_project_registry
    from memora.infrastructure.notes.adapter import BasicMemoryAdapter
    from memora.infrastructure.engines.basic_memory import dialect
    import basic_memory as bm
    import sqlite3 as db
"""
        names = list(imports(source, "memora.api.projects"))
        violations = {
            name
            for name in names
            if engine_interface_violation("api", Path("api/workspace.py"), name)
        }
        for required in (
            "memora.manager",
            "httpx",
            "memora.infrastructure.config",
            "memora.infrastructure.runtime.registry",
            "memora.infrastructure.notes.views",
            "memora.infrastructure.notes.adapter",
            "memora.infrastructure.engines.basic_memory.dialect",
            "basic_memory",
            "sqlite3",
        ):
            self.assertTrue(
                any(
                    violation == required or violation.startswith(required + ".")
                    for violation in violations
                ),
                required,
            )
        self.assertIsNotNone(
            engine_interface_violation(
                "application",
                Path("application/projects.py"),
                "memora.infrastructure.engines.basic_memory.search_client",
            )
        )
        self.assertIsNone(
            engine_interface_violation(
                "domain",
                Path("domain/engine.py"),
                "memora.domain.engine",
            )
        )
        self.assertIsNotNone(
            engine_interface_violation("domain", Path("domain/engine.py"), "pathlib")
        )
        # The first-round initialization exemption allows only asyncpg.
        self.assertIsNone(
            engine_interface_violation(
                "application", Path("application/initialization.py"), "asyncpg"
            )
        )
        self.assertIsNotNone(
            engine_interface_violation(
                "application",
                Path("application/initialization.py"),
                "memora.manager",
            )
        )
        self.assertIsNotNone(
            engine_interface_violation(
                "application",
                Path("application/initialization.py"),
                "httpx",
            )
        )
        # API has zero exemptions.
        self.assertIsNotNone(
            engine_interface_violation(
                "api", Path("api/workspace.py"), "memora.manager"
            )
        )
        self.assertIsNotNone(
            engine_interface_violation("api", Path("api/workspace.py"), "httpx")
        )

    def test_configuration_does_not_export_secrets(self):
        def mutations(source: str) -> list[int]:
            return [
                node.lineno
                for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Subscript)
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and ast.unparse(node.value) == "os.environ"
                or isinstance(node, ast.Call)
                and ast.unparse(node.func)
                in {
                    "os.putenv",
                    "os.environ.update",
                    "os.environ.pop",
                    "os.environ.setdefault",
                }
            ]

        for path in (
            ROOT / "settings.py",
            ROOT / "cli.py",
            ROOT / "infrastructure/deployment.py",
        ):
            self.assertEqual(mutations(path.read_text("utf8")), [], path)
        self.assertEqual(
            mutations("os.environ['KEY']='x'\nos.environ.update(data)"), [1, 2]
        )

    def test_project_services_do_not_reverse_import_projects_facade(self):
        project_services_dir = ROOT / "application" / "project_services"
        files = sorted(project_services_dir.rglob("*.py"))
        self.assertTrue(files, project_services_dir)

        def facade_violations(source: str, package: str) -> list[str]:
            return [
                name
                for name in imports(source, package)
                if _matches_root(name, "memora.application.projects")
            ]

        for path in files:
            package = ".".join(path.parent.relative_to(ROOT.parent).parts)
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertEqual(
                    facade_violations(path.read_text(encoding="utf-8"), package), []
                )

        bad_source = """
from .. import projects as facade
def helper():
    from memora.application.projects import ProjectService
    import memora.application.projects as pj
"""
        self.assertEqual(
            facade_violations(bad_source, "memora.application.project_services"),
            [
                "memora.application.projects",
                "memora.application.projects.ProjectService",
                "memora.application.projects",
            ],
        )

    def test_startup_hooks_and_api_do_not_call_private_project_publication(self):
        def private_publication_accesses(source: str) -> list[tuple[int, str]]:
            found: list[tuple[int, str]] = []
            for node in ast.walk(ast.parse(source)):
                if (
                    isinstance(node, ast.Attribute) and node.attr.startswith("_publish")
                ) or (
                    isinstance(node, ast.Call)
                    and ast.unparse(node.func) == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                    and node.args[1].value.startswith("_publish")
                ):
                    found.append((node.lineno, ast.unparse(node)))
            return sorted(found)

        targets = [ROOT / "app.py", *sorted((ROOT / "api").rglob("*.py"))]
        self.assertTrue(targets)
        for path in targets:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertEqual(
                    private_publication_accesses(path.read_text(encoding="utf-8")),
                    [],
                )

        bad_startup_hook = """
async def publish_before_start(storage):
    ok = await projects._publish_all(workspaces, shared=True)
    second = await service._publish(workspace)
    fn = getattr(projects, "_publish_all")
    return ok and second and bool(fn)
"""
        self.assertEqual(
            [line for line, _ in private_publication_accesses(bad_startup_hook)],
            [3, 4, 5],
        )
