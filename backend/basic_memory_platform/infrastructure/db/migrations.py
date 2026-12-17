"""Versioned platform schema migration operations."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection


def _config() -> Config:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    return config


def upgrade(connection: Connection) -> None:
    config = _config()
    config.attributes["connection"] = connection
    tables = set(inspect(connection).get_table_names())
    if "alembic_version" not in tables and {"user_account", "workspace"} <= tables:
        # Adopt the unversioned schema created by the previous release.
        command.stamp(config, "0001_baseline")
    command.upgrade(config, "head")


def assert_current(connection: Connection) -> None:
    tables = set(inspect(connection).get_table_names())
    if "alembic_version" not in tables:
        raise RuntimeError(
            "Platform database is not migrated. Run `basic-memory-platform db upgrade`."
        )
    current = connection.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one_or_none()
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if current != head:
        raise RuntimeError(
            "Platform database schema is behind this release. "
            "Run `basic-memory-platform db upgrade` before starting the server."
        )
