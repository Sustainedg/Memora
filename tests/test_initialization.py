"""First-run acceptance with temporary real SQLite files and no upstream install."""

import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import asyncpg
from fastapi.testclient import TestClient
from memora.api.bootstrap import bootstrap_app
from memora.infrastructure.deployment import configure, save_state
from pwdlib import PasswordHash
from sqlalchemy.engine import make_url

DATA = {
    "email": "owner@example.org",
    "password": "temporary-password",
    "model": "zh",
    "rerank": True,
}


class InitializationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        for key in (
            "MEMORA_SECRET_KEY",
            "MEMORA_DATABASE_URL",
            "MEMORA_ENGINE_MODE",
            "BMP_SECRET_KEY",
            "BMP_DATABASE_URL",
            "BMP_ENGINE_MODE",
        ):
            os.environ.pop(key, None)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertFalse(configure(self.root))
        self.code = (self.root / "setup.code").read_text("utf8")
        self.headers = {"Origin": "http://testserver", "X-Setup-Code": self.code}

    def server(self) -> TestClient:
        app = bootstrap_app(self.root, "0.0.0.0", lambda: None)
        return self.enterContext(TestClient(app))

    def finish(self, client: TestClient) -> dict[str, str]:
        for _ in range(150):
            state = client.get("/api/bootstrap")
            self.assertEqual(state.headers["cache-control"], "no-store")
            if state.json()["status"] != "running":
                return state.json()
            time.sleep(0.04)
        self.fail("Initialization did not finish")

    def test_first_owner_settings_and_restart(self) -> None:
        client = self.server()
        self.assertEqual(
            client.get("/", follow_redirects=False).headers["location"], "/initialize"
        )
        self.assertEqual(client.post("/api/register", json=DATA).status_code, 404)
        result = client.post("/api/bootstrap", headers=self.headers, json=DATA)
        self.assertEqual(result.status_code, 202)
        self.assertEqual(
            client.post("/api/bootstrap", headers=self.headers, json=DATA).status_code,
            409,
        )
        state = self.finish(client)
        self.assertEqual(state["status"], "starting")
        self.assertEqual(state["id"], result.json()["id"])
        self.assertNotIn(self.code, json.dumps(state))
        with closing(sqlite3.connect(self.root / "platform.db")) as db:
            owner = db.execute(
                "SELECT email,password_hash,is_admin FROM user_account"
            ).fetchall()
            self.assertEqual(len(owner), 1)
            self.assertEqual(owner[0][0], DATA["email"])
            self.assertTrue(
                PasswordHash.recommended().verify(DATA["password"], owner[0][1])
            )
            self.assertTrue(owner[0][2])
            self.assertEqual(
                db.execute("SELECT visibility FROM project").fetchone(),
                ("user_private",),
            )
        config = json.loads(
            (self.root / "shared-engine/config/config.json").read_text("utf8")
        )
        self.assertEqual(config["semantic_embedding_dimensions"], 512)
        self.assertTrue(config["reranker_enabled"])
        self.assertTrue(configure(self.root))
        self.assertTrue(configure(self.root).shared)
        self.assertNotIn("MEMORA_SECRET_KEY", os.environ)
        self.assertNotIn(
            DATA["password"], (self.root / "deployment.json").read_text("utf8")
        )

    def test_denials_and_validation_never_echo_secrets(self) -> None:
        client = self.server()
        for headers in (
            {"Origin": "http://testserver"},
            self.headers | {"Origin": "https://external.example"},
        ):
            self.assertEqual(
                client.post("/api/bootstrap", headers=headers, json=DATA).status_code,
                403,
            )
        for changes in (
            {"model": "arbitrary"},
            {"model": "openai"},
            {"postgres": {"password": "never-echo"}},
            {"data_dir": "unexpected"},
        ):
            result = client.post(
                "/api/bootstrap", headers=self.headers, json=DATA | changes
            )
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(DATA["password"], result.text)
            self.assertNotIn("never-echo", result.text)
        self.assertFalse((self.root / "platform.db").exists())

    def test_occupied_database_and_interrupted_task(self) -> None:
        save_state(self.root, "first", "running")
        client = self.server()
        self.assertEqual(self.finish(client)["status"], "interrupted")
        with closing(sqlite3.connect(self.root / "platform.db")) as db:
            db.execute("CREATE TABLE existing(id integer)")
        self.assertEqual(
            client.post("/api/bootstrap", headers=self.headers, json=DATA).status_code,
            202,
        )
        self.assertEqual(self.finish(client)["status"], "occupied")
        self.assertFalse((self.root / "deployment.json").exists())

    def test_missing_legacy_key_does_not_offer_setup(self) -> None:
        (self.root / "setup.code").unlink()
        (self.root / "platform.db").touch()
        with self.assertRaises(RuntimeError):
            configure(self.root)
        os.environ["MEMORA_SECRET_KEY"] = "existing-deployment"
        self.assertTrue(configure(self.root))
        self.assertFalse((self.root / "setup.code").exists())

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_SETUP_POSTGRES_URL"),
        "Requires disposable PostgreSQL cluster with an empty platform database",
    )
    def test_postgres_setup_and_invalid_credentials_retry(self) -> None:
        url = make_url(os.environ["MEMORA_TEST_SETUP_POSTGRES_URL"])
        client = self.server()
        pg = {
            "host": url.host,
            "port": url.port,
            "username": url.username,
            "password": url.password,
            "database": url.database,
        }
        submit = DATA | {"postgres": pg}
        bad = submit | {"postgres": pg | {"password": "temporary-invalid"}}
        self.assertEqual(
            client.post("/api/bootstrap", json=bad, headers=self.headers).status_code,
            202,
        )
        self.assertEqual(self.finish(client)["status"], "database")
        self.assertFalse((self.root / "deployment.json").exists())
        # Only inject the post-CREATE filesystem failure. PostgreSQL is real.
        with patch(
            "memora.infrastructure.config.WorkspaceConfigStore.update",
            side_effect=OSError,
        ):
            self.assertEqual(
                client.post(
                    "/api/bootstrap", json=submit, headers=self.headers
                ).status_code,
                202,
            )
            self.assertEqual(self.finish(client)["status"], "database")
        journal = json.loads((self.root / "engine-provision.json").read_text("utf8"))
        self.assertNotIn(pg["password"], json.dumps(journal))
        self.assertEqual(
            client.post(
                "/api/bootstrap", json=submit, headers=self.headers
            ).status_code,
            202,
        )
        self.assertEqual(self.finish(client)["status"], "starting")

        async def verify() -> None:
            connection = await asyncpg.connect(
                host=url.host,
                port=url.port,
                database=url.database,
                user=url.username,
                password=url.password,
                timeout=5,
            )
            try:
                self.assertEqual(
                    await connection.fetchval(
                        "SELECT count(*) FROM user_account WHERE is_admin"
                    ),
                    1,
                )
                self.assertEqual(
                    await connection.fetchval(
                        "SELECT oid FROM pg_database WHERE datname='basic_memory_shared'"
                    ),
                    journal["oid"],
                )
                self.assertTrue(
                    await connection.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname='basic_memory_shared')"
                    )
                )
            finally:
                await connection.close()

        asyncio.run(verify())
        self.assertTrue(configure(self.root))
        self.assertEqual(make_url(configure(self.root).database_url), url)

    def test_remote_model_secret_and_publication_recovery(self) -> None:
        client = self.server()
        data = DATA | {"model": "openai", "api_key": "private-example-value"}
        result = client.post("/api/bootstrap", headers=self.headers, json=data)
        self.assertEqual(result.status_code, 202)
        state = self.finish(client)
        self.assertEqual(state["status"], "starting")
        self.assertNotIn(data["api_key"], json.dumps(state))
        config = json.loads(
            (self.root / "shared-engine/config/config.json").read_text("utf8")
        )
        self.assertEqual(config["semantic_embedding_provider"], "openai")
        self.assertEqual(config["semantic_embedding_dimensions"], 1536)
        self.assertEqual(config["semantic_embedding_api_key"], data["api_key"])
        self.assertNotIn(
            data["api_key"], (self.root / "setup-state.json").read_text("utf8")
        )
        committed = self.root / "deployment.json"
        before = committed.read_bytes()
        committed.replace(self.root / "deployment.pending")
        save_state(self.root, state["id"], "running")
        retry = self.server()
        self.assertEqual(
            retry.post("/api/bootstrap", headers=self.headers, json=data).status_code,
            202,
        )
        self.assertEqual(self.finish(retry)["status"], "starting")
        self.assertEqual(committed.read_bytes(), before)

    def test_custom_embedding_endpoint_is_configured(self) -> None:
        client = self.server()
        data = DATA | {
            "model": "custom",
            "api_key": "{{SECRET_lk3pmn9q}}",
            "api_base": "https://relay.example.com/v1",
            "embedding_model": "BAAI/bge-m3",
            "dimensions": 1024,
        }
        result = client.post("/api/bootstrap", headers=self.headers, json=data)
        self.assertEqual(result.status_code, 202)
        state = self.finish(client)
        self.assertEqual(state["status"], "starting")
        self.assertNotIn(data["api_key"], json.dumps(state))
        config = json.loads(
            (self.root / "shared-engine/config/config.json").read_text("utf8")
        )
        self.assertEqual(config["semantic_embedding_provider"], "openai")
        self.assertEqual(config["semantic_embedding_api_base"], data["api_base"])
        self.assertEqual(config["semantic_embedding_model"], "BAAI/bge-m3")
        self.assertEqual(config["semantic_embedding_dimensions"], 1024)
        self.assertEqual(config["semantic_embedding_api_key"], data["api_key"])

    def test_custom_endpoint_requires_address_model_and_dimensions(self) -> None:
        client = self.server()
        base = {
            "model": "custom",
            "api_key": "{{SECRET_lk3pmn9q}}",
            "api_base": "https://relay.example.com/v1",
            "embedding_model": "BAAI/bge-m3",
            "dimensions": 1024,
        }
        for changes in (
            {"api_base": None},
            {"embedding_model": None},
            {"dimensions": None},
            {"api_key": None},
            {"api_base": "relay.example.com/v1"},
            {"api_base": "ftp://relay.example.com"},
            {"api_base": "https://relay.example.com/v1 space"},
        ):
            result = client.post(
                "/api/bootstrap", headers=self.headers, json=base | changes
            )
            self.assertEqual(result.status_code, 422, changes)
            self.assertNotIn(base["api_key"], result.text)
        result = client.post(
            "/api/bootstrap",
            headers=self.headers,
            json=DATA | {"model": "zh", "api_key": "{{SECRET_lk3pmn9q}}"},
        )
        self.assertEqual(result.status_code, 422)
        self.assertFalse((self.root / "platform.db").exists())
