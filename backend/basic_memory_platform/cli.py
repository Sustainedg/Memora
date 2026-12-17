"""Platform database administration and server commands."""

import argparse
import asyncio
import os

import uvicorn


def main() -> None:
    """Run an explicit database command or start the management server."""
    parser = argparse.ArgumentParser(prog="basic-memory-platform")
    commands = parser.add_subparsers(dest="command")
    database = commands.add_parser("db", help="Manage platform database schema")
    database.add_subparsers(dest="database_command", required=True).add_parser(
        "upgrade", help="Apply pending versioned schema migrations"
    )
    args = parser.parse_args()
    if args.command == "db":
        from basic_memory_platform.infrastructure.db.session import upgrade_database

        asyncio.run(upgrade_database())
        return
    uvicorn.run(
        "basic_memory_platform.app:app",
        host=os.getenv("BMP_HOST", "127.0.0.1"),
        port=int(os.getenv("BMP_PORT", "8787")),
    )
