"""Regression tests for BUG-09: maintenance endpoints must not leak a raw 500 /
traceback when the database is locked (sqlite3.OperationalError)."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from click.testing import CliRunner
from fastapi.testclient import TestClient

import tieba_analytics.api.app as api_app
from tieba_analytics import cli as cli_mod
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.mock_aiotieba import MockAioTiebaClient


def _cfg(tmp: Path) -> AppConfig:
    return AppConfig(
        tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0),
        llm=LLMConfig(provider="offline"),
        db_path=tmp / "api.db",
        output_dir=tmp / "out",
        api_token="",
    )


class TestBug09Api(unittest.TestCase):
    def test_vacuum_locked_returns_503(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = api_app.create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                with mock.patch.object(AnalyticsDatabase, "vacuum",
                                       side_effect=sqlite3.OperationalError("database is locked")):
                    res = client.post("/api/v1/maintenance/vacuum")
            self.assertEqual(res.status_code, 503)
            # 次要项3：detail 脱敏，不携带原始异常细节。
            self.assertEqual(res.json()["detail"], "数据库忙，请稍后重试")
            self.assertNotIn("locked", res.json()["detail"])

    def test_rebuild_fts_locked_returns_503(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = api_app.create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                with mock.patch.object(AnalyticsDatabase, "rebuild_fts",
                                       side_effect=sqlite3.OperationalError("database is locked")):
                    res = client.post("/api/v1/maintenance/fts/rebuild")
            # Either 503 (locked) or 409 (FTS unavailable in this interpreter);
            # never a bare 500.
            self.assertIn(res.status_code, (503, 409))


class TestBug06UserKeyPathRoute(unittest.TestCase):
    def _client(self, tmp: Path) -> TestClient:
        return TestClient(api_app.create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient))

    def test_slash_user_key_reaches_handler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(Path(tmp)) as client:
                res = client.get("/api/v1/archive/users/un:a/b")
            # 命中路由后是业务 404（User not found），而非路由缺失的 {"detail": "Not Found"}
            self.assertEqual(res.status_code, 404)
            self.assertIn("un:a/b", res.json()["detail"])

    def test_delete_slash_user_key_reaches_handler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(Path(tmp)) as client:
                res = client.delete("/api/v1/maintenance/users/un:x/y")
            self.assertEqual(res.status_code, 404)
            self.assertIn("un:x/y", res.json()["detail"])


class TestBug08GlobalBusyHandler(unittest.TestCase):
    def test_locked_delete_user_returns_503(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = api_app.create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                with mock.patch.object(AnalyticsDatabase, "delete_user",
                                       side_effect=sqlite3.OperationalError("database is locked")):
                    res = client.delete("/api/v1/maintenance/users/tb.1.x")
            self.assertEqual(res.status_code, 503)  # 不再裸 500
            self.assertEqual(res.json()["detail"], "数据库忙，请稍后重试")


class TestBug09Cli(unittest.TestCase):
    def test_vacuum_locked_is_click_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            with mock.patch.object(cli_mod, "AnalyticsDatabase") as db_cls:
                db_cls.return_value.vacuum.side_effect = sqlite3.OperationalError("database is locked")
                result = CliRunner().invoke(cli_mod.db_vacuum, obj=cfg)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("数据库忙", result.output)

    def test_rebuild_fts_locked_is_click_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            with mock.patch.object(cli_mod, "AnalyticsDatabase") as db_cls:
                db_cls.return_value._fts_enabled = True
                db_cls.return_value.rebuild_fts.side_effect = sqlite3.OperationalError("database is locked")
                result = CliRunner().invoke(cli_mod.db_rebuild_fts, obj=cfg)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("数据库忙", result.output)


if __name__ == "__main__":
    unittest.main()
