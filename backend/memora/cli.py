"""Platform database administration and server commands."""

import argparse
import asyncio
from pathlib import Path

import uvicorn

from memora import __version__
from memora.infrastructure import environment
from memora.infrastructure.deployment import configure, data_root


def activate_release(root: Path) -> None:
    """Run the release the pointer records instead of the installed copy.

    A platform that was upgraded in place keeps the new release in the data
    directory. Starting the platform activates that release, so a container
    that is recreated runs the version the administrator installed.

    Only a newer release is activated. A container image that is rebuilt with
    a newer platform must not be downgraded to the version the data directory
    happens to remember.
    """
    if environment.get("RELEASE_BOOT") == "1":
        return
    from memora.infrastructure.runtime import releases

    pointer = releases.read_pointer(root)
    if pointer is None:
        return
    target = Path(pointer.path)
    if not releases.has_release_package(target):
        return
    if not releases.version_gt(pointer.version, __version__):
        return
    releases.exec_release(target)


def main(prog: str = "memora") -> None:
    """Run an explicit database command or start the management server."""
    parser = argparse.ArgumentParser(prog=prog)
    commands = parser.add_subparsers(dest="command")
    database = commands.add_parser("db", help="Manage platform database schema")
    database.add_subparsers(dest="database_command", required=True).add_parser(
        "upgrade", help="Apply pending versioned schema migrations"
    )
    args = parser.parse_args()
    root = data_root()
    host = environment.get("HOST") or "127.0.0.1"
    port = int(environment.get("PORT") or "8787")
    if args.command != "db":
        activate_release(root)
    if not configure(root):
        if args.command == "db":
            parser.error(
                "Open the platform in a browser to initialize a new installation."
            )
        from memora.api.bootstrap import bootstrap_app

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
        from memora.infrastructure.db.session import upgrade_database

        asyncio.run(upgrade_database())
        return
    from memora.application.installations import set_auto_sync_default

    set_auto_sync_default(True)
    uvicorn.run(
        "memora.app:app",
        host=host,
        port=port,
    )


if __name__ == "__main__":
    main()
