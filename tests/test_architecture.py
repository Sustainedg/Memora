"""Check static import boundaries, including local and relative imports."""

import ast
import unittest
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "backend" / "basic_memory_platform"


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

    def test_guard_detects_aliases_and_nested_imports(self):
        source = """
from .. import api as routes
def read():
    import sqlalchemy as db
    from .projects import normalize
"""
        names = list(imports(source, "basic_memory_platform.domain"))
        self.assertEqual([forbidden("domain", n) for n in names], [True, True, False])
        self.assertTrue(forbidden("application", names[0]))
