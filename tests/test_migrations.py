"""Migration checks for fresh and legacy unversioned platform databases."""

import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from basic_memory_platform.infrastructure.db.migrations import assert_current, upgrade
from sqlalchemy import create_engine, inspect, text


class PlatformMigrationTests(unittest.TestCase):
    def test_legacy_database_is_adopted_and_projects_are_backfilled(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path = Path(temporary) / "platform.db"
            engine = create_engine(f"sqlite:///{database_path}")
            owner_id = uuid4().hex
            workspace_id = uuid4().hex
            home = Path(temporary) / "users" / owner_id

            with engine.begin() as connection:
                with self.assertRaisesRegex(RuntimeError, "db upgrade"):
                    assert_current(connection)
                self.assertNotIn(
                    "alembic_version", inspect(connection).get_table_names()
                )

                connection.exec_driver_sql(
                    "CREATE TABLE user_account ("
                    "id CHAR(32) PRIMARY KEY, email VARCHAR(320) NOT NULL UNIQUE, "
                    "password_hash VARCHAR(255) NOT NULL, is_admin BOOLEAN NOT NULL "
                    "DEFAULT 0, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
                )
                connection.exec_driver_sql(
                    "CREATE TABLE workspace ("
                    "id CHAR(32) PRIMARY KEY, owner_id CHAR(32) NOT NULL UNIQUE "
                    "REFERENCES user_account(id), data_dir VARCHAR(2048) NOT NULL UNIQUE)"
                )
                connection.exec_driver_sql(
                    "INSERT INTO user_account (id, email, password_hash, is_admin) "
                    "VALUES (?, ?, ?, ?)",
                    (owner_id, "legacy@example.com", "hash", False),
                )
                connection.exec_driver_sql(
                    "INSERT INTO workspace (id, owner_id, data_dir) VALUES (?, ?, ?)",
                    (workspace_id, owner_id, str(home)),
                )

                upgrade(connection)
                assert_current(connection)
                admin_flag = connection.execute(
                    text("SELECT is_admin FROM user_account WHERE id=:id"),
                    {"id": owner_id},
                ).scalar_one()
                project = connection.execute(
                    text(
                        "SELECT name, memory_project_name, root_path, is_default, state "
                        "FROM project WHERE workspace_id=:workspace_id"
                    ),
                    {"workspace_id": workspace_id},
                ).one()

            self.assertTrue(admin_flag)
            self.assertEqual(project.name, "Personal")
            self.assertEqual(project.memory_project_name, "main")
            self.assertEqual(project.root_path, str((home / "notes").resolve()))
            self.assertTrue(project.is_default)
            self.assertEqual(project.state, "active")
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
