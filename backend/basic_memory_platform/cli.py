"""Platform database administration and server commands."""

import argparse
import asyncio
import os
from pathlib import Path

import uvicorn

from basic_memory_platform.infrastructure.deployment import configure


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
