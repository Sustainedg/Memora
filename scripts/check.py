"""Run the same checks locally and in CI. Stop at the first failure."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*command: str, cwd: Path = ROOT) -> None:
    print("+", *command, flush=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "backend"), PYTHONUTF8="1")
    result = subprocess.run(command, cwd=cwd, env=env)
    if result.returncode:
        raise SystemExit(result.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--install", action="store_true", help="Install dependencies first"
    )
    args = parser.parse_args()
    pnpm = shutil.which("pnpm")
    if not pnpm:
        raise SystemExit("pnpm is required")
    frontend = ROOT / "frontend"
    if args.install:
        run(pnpm, "install", "--frozen-lockfile", cwd=frontend)
    for task in ("lint", "format:check", "test", "build"):
        run(pnpm, "run", task, cwd=frontend)

    # The wheel bundles frontend/dist, so build the UI before installing Python.
    python = (sys.executable, "-m")
    if args.install:
        run(*python, "pip", "install", ".[dev]")
    paths = ("backend", "compat", "tests", "scripts")
    run(*python, "ruff", "check", *paths)
    run(*python, "ruff", "format", "--check", *paths)
    run(*python, "unittest", "discover", "-s", "tests")


if __name__ == "__main__":
    main()
