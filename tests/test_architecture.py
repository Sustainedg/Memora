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
    "logs",
    "memory.db",
    "memora",
    "notes",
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
