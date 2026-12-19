"""Platform database administration and server commands."""

import argparse
import asyncio
import os
from pathlib import Path

import uvicorn

from basic_memory_platform import __version__
from basic_memory_platform.infrastructure.deployment import configure


def activate_release(root: Path) -> None:
    """Run the release the pointer records instead of the installed copy.

    A platform that was upgraded in place keeps the new release in the data
    directory. Starting the platform activates that release, so a container
    that is recreated runs the version the administrator installed.

    Only a newer release is activated. A container image that is rebuilt with
    a newer platform must not be downgraded to the version the data directory
    happens to remember.
    """
    if os.getenv("BMP_RELEASE_BOOT") == "1":
        return
    from basic_memory_platform.infrastructure.runtime import releases

    pointer = releases.read_pointer(root)
    if pointer is None:
        return
    target = Path(pointer.path)
    if not (target / releases.PACKAGE / "__init__.py").is_file():
        return
    if not releases.version_gt(pointer.version, __version__):
        return
    releases.exec_release(target)


def main() -> None:
    """Run an explicit database command or start the management server."""
    parser = argparse.ArgumentParser(prog="basic-memory-platform")
    commands = parser.add_subparsers(dest="command")
    database = commands.add_parser("db", help="Manage platform database schema")
    database.add_subparsers(dest="database_command", required=True).add_parser(
        "upgrade", help="Apply pending versioned schema migrations"
    )
    args = parser.parse_args()
    root = Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve()
    host = os.getenv("BMP_HOST", "127.0.0.1")
    port = int(os.getenv("BMP_PORT", "8787"))
    if args.command != "db":
        activate_release(root)
    if not configure(root):
        if args.command == "db":
            parser.error(
                "Open the platform in a browser to initialize a new installation."
            )
        from basic_memory_platform.api.bootstrap import bootstrap_app

        def shutdown() -> None:
            server.should_exit = True

        server = uvicorn.Server(
            uvicorn.Config(
                bootstrap_app(root, host, shutdown),
                host=host,
                port=port,
                proxy_headers=False,
            )
        )
        server.run()
        if not (root / "deployment.json").exists():
            return
        configure(root)
    if (root / "deployment.json").exists():
        (root / "engine-provision.json").unlink(missing_ok=True)
        (root / "setup.code").unlink(missing_ok=True)
        (root / "setup-state.json").unlink(missing_ok=True)
    if args.command == "db":
        from basic_memory_platform.infrastructure.db.session import upgrade_database

        asyncio.run(upgrade_database())
        return
    uvicorn.run(
        "basic_memory_platform.app:app",
        host=host,
        port=port,
    )


if __name__ == "__main__":
    main()
