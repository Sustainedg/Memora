"""Tests for deployment-wide runtime configuration."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from memora import manager
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout


class RuntimeConfigurationTests(unittest.TestCase):
    def test_sqlite_is_the_default_workspace_backend(self) -> None:
        with patch.object(manager, "POSTGRES_ADMIN_URL", None):
            self.assertEqual(
                manager.workspace_database_settings("user-id"),
                {"database_backend": "sqlite"},
            )

    def test_postgres_backend_creates_per_workspace_connection_urls(self) -> None:
        with patch.object(
            manager,
            "POSTGRES_ADMIN_URL",
            "postgresql+asyncpg://platform:secret@db:5432/platform",
        ):
            first = manager.workspace_database_settings(
                "11111111-1111-1111-1111-111111111111"
            )
            second = manager.workspace_database_settings(
                "22222222-2222-2222-2222-222222222222"
            )
        self.assertEqual(first["database_backend"], "postgres")
        self.assertNotEqual(first["database_url"], second["database_url"])
        self.assertTrue(
            first["database_url"].endswith(
                "/basic_memory_11111111111111111111111111111111"
            )
        )

    def test_workspace_process_drops_host_credentials_and_database_overrides(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = UserStorage.for_owner(Path(temporary), str(uuid4()))
            ensure_user_layout(storage)
            with patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "host-secret",
                    "BASIC_MEMORY_DATABASE_URL": "postgresql://shared",
                    "MEMORA_SECRET_KEY": "platform-secret",
                    "UNRELATED_HOST_SETTING": "host-only",
                },
            ):
                environment = manager.workspace_environment(storage)
            self.assertNotIn("OPENAI_API_KEY", environment)
            self.assertNotIn("BASIC_MEMORY_DATABASE_URL", environment)
            self.assertNotIn("MEMORA_SECRET_KEY", environment)
            self.assertNotIn("UNRELATED_HOST_SETTING", environment)
            self.assertEqual(
                environment["BASIC_MEMORY_CONFIG_DIR"], str(storage.basic_memory_dir)
            )
            self.assertEqual(
                environment["BASIC_MEMORY_HOME"], str(storage.placeholder_dir)
            )
            self.assertNotEqual(storage.placeholder_dir, storage.project_root_dir)
            self.assertEqual(
                storage.config_file,
                storage.basic_memory_dir / "config.json",
            )


if __name__ == "__main__":
    unittest.main()
