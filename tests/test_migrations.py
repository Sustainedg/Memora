"""Migration checks for fresh and legacy unversioned platform databases."""

import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from memora.infrastructure.db.migrations import assert_current, upgrade
from memora.infrastructure.db.models import (
    Agent,
    Project,
    ProjectAgentGrant,
    User,
    Workspace,
)
from sqlalchemy import create_engine, func, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine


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
                self.assertIn("account_profile", inspect(connection).get_table_names())
                self.assertEqual(
                    connection.scalar(text("SELECT count(*) FROM account_profile")), 0
                )
                admin_flag = connection.execute(
                    text("SELECT is_admin FROM user_account WHERE id=:id"),
                    {"id": owner_id},
                ).scalar_one()
                project = connection.execute(
                    text(
                        "SELECT name, memory_project_name, root_path, is_default, state, visibility, owner_agent_id "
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
            self.assertEqual(project.visibility, "user_private")
            self.assertIsNone(project.owner_agent_id)
            engine.dispose()


class AgentConstraintTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_agent_constraints(self):
        await self.verify_constraints("sqlite+aiosqlite:///:memory:")

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_POSTGRES_URL"),
        "Requires a disposable PostgreSQL database",
    )
    async def test_postgres_agent_constraints(self):
        await self.verify_constraints(os.environ["MEMORA_TEST_POSTGRES_URL"])

    async def verify_constraints(self, url: str):
        engine = create_async_engine(url)
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as conn:
            if engine.dialect.name == "postgresql":
                schema = "test_" + uuid4().hex
                await conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
                await conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            else:
                await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            await conn.run_sync(upgrade)
            await conn.run_sync(assert_current)
            first, second, agent = [str(uuid4()) for _ in range(3)]
            for workspace in [first, second]:
                owner = str(uuid4())
                await conn.execute(
                    User.__table__.insert().values(
                        id=owner, email=owner, password_hash="test"
                    )
                )
                await conn.execute(
                    Workspace.__table__.insert().values(
                        id=workspace, owner_id=owner, data_dir=workspace
                    )
                )
            await conn.execute(
                Agent.__table__.insert().values(
                    id=agent,
                    workspace_id=first,
                    name="private",
                    request_id=str(uuid4()),
                    status="active",
                )
            )

            async def bind(workspace, owner, visibility):
                name = str(uuid4())
                await conn.execute(
                    Project.__table__.insert().values(
                        workspace_id=workspace,
                        id=name,
                        name=name,
                        memory_project_name=name,
                        root_path=name,
                        visibility=visibility,
                        owner_agent_id=owner,
                    )
                )

                return name

            for workspace, owner, visibility in [
                (second, agent, "agent_private"),
                (first, None, "agent_private"),
                (first, agent, "user_private"),
                (first, agent, "workspace_shared"),
                (first, None, "public"),
            ]:
                with self.assertRaises(IntegrityError):
                    async with conn.begin_nested():
                        await bind(workspace, owner, visibility)
            shared = await bind(first, None, "workspace_shared")
            foreign = await bind(second, None, "workspace_shared")
            for workspace, pid, access in [
                (first, foreign, "read"),
                (second, foreign, "read"),
                (first, shared, "admin"),
            ]:
                with self.assertRaises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            ProjectAgentGrant.__table__.insert().values(
                                workspace_id=workspace,
                                agent_id=agent,
                                project_id=pid,
                                access=access,
                                granted_by_user_id=owner,
                                created_at=func.now(),
                            )
                        )
            await bind(first, agent, "agent_private")
            with self.assertRaises(IntegrityError):
                async with conn.begin_nested():
                    await bind(first, agent, "agent_private")
            await conn.rollback()


class ProjectDirectoryConstraintTests(unittest.IsolatedAsyncioTestCase):
    async def test_directory_key_unique_per_workspace_and_null_history_allowed(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as conn:
            await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            await conn.run_sync(upgrade)
            await conn.run_sync(assert_current)
            first, second = [str(uuid4()) for _ in range(2)]
            for workspace in (first, second):
                owner = str(uuid4())
                await conn.execute(
                    User.__table__.insert().values(
                        id=owner, email=owner, password_hash="test"
                    )
                )
                await conn.execute(
                    Workspace.__table__.insert().values(
                        id=workspace, owner_id=owner, data_dir=workspace
                    )
                )
            for _ in range(2):
                row_id = str(uuid4())
                await conn.execute(
                    Project.__table__.insert().values(
                        workspace_id=first,
                        id=row_id,
                        name=row_id,
                        memory_project_name=row_id,
                        root_path=row_id,
                    )
                )
            for workspace in (first, second):
                row_id = str(uuid4())
                await conn.execute(
                    Project.__table__.insert().values(
                        workspace_id=workspace,
                        id=row_id,
                        name=row_id,
                        memory_project_name=row_id,
                        root_path=row_id,
                        directory_name="Work",
                        directory_key="work",
                    )
                )
            with self.assertRaises(IntegrityError):
                async with conn.begin_nested():
                    row_id = str(uuid4())
                    await conn.execute(
                        Project.__table__.insert().values(
                            workspace_id=first,
                            id=row_id,
                            name=row_id,
                            memory_project_name=row_id,
                            root_path=row_id,
                            directory_name="work",
                            directory_key="work",
                        )
                    )
            await conn.rollback()


if __name__ == "__main__":
    unittest.main()
