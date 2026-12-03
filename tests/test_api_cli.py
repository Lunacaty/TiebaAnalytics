"""FastAPI REST endpoint and Click CLI smoke tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner
from fastapi.testclient import TestClient

from tieba_scholar.api.app import create_app
from tieba_scholar.cli import main as cli_main
from tieba_scholar.config import AppConfig, LLMConfig, TiebaConfig

from tests.mock_aiotieba import MockAioTiebaClient


class TestApiAndCli(unittest.TestCase):
    def test_fastapi_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=200.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "api.db",
                output_dir=Path(tmp) / "out",
            )
            app = create_app(cfg, client_factory=MockAioTiebaClient)
            client = TestClient(app)

            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/").status_code, 200)

            res_f = client.post(
                "/api/v1/forums/analyze",
                json={"forum_name": "显卡", "strategy": "member_list", "pages": 1, "with_ai": True},
            )
            self.assertEqual(res_f.status_code, 200)
            body_f = res_f.json()
            self.assertEqual(body_f["report"]["summary"]["valid_user_count"], 21)
            self.assertIn("executive_summary", body_f["ai_analysis"])

            res_u = client.post(
                "/api/v1/users/analyze",
                json={"identifier": "tb.1.mock002", "with_ai": True},
            )
            self.assertEqual(res_u.status_code, 200)
            body_u = res_u.json()
            self.assertEqual(body_u["report"]["temporal_dynamics"]["total_collected_threads"], 2)
            self.assertIn("community_role", body_u["ai_analysis"])

            snaps = client.get("/api/v1/snapshots").json()
            self.assertEqual(len(snaps), 1)

    def test_cli_help(self) -> None:
        runner = CliRunner()
        res = runner.invoke(cli_main, ["--help"])
        self.assertEqual(res.exit_code, 0)
        for cmd in ("forum", "drilldown", "user", "compare", "export", "serve"):
            self.assertIn(cmd, res.output)


if __name__ == "__main__":
    unittest.main()
