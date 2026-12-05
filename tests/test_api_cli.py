"""FastAPI REST endpoint and Click CLI smoke tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from click.testing import CliRunner
from fastapi.testclient import TestClient

from tieba_analytics.api.app import create_app
from tieba_analytics.cli import main as cli_main
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig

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
            index = client.get("/")
            self.assertEqual(index.status_code, 200)
            self.assertEqual(index.json()["docs"], "/docs")
            # No bundled HTML console: the root endpoint is JSON, not a page.
            self.assertNotIn("text/html", index.headers.get("content-type", ""))

            res_f = client.post(
                "/api/v1/collect/forum",
                json={"forum_name": "显卡", "strategy": "member_list", "pages": 1, "with_ai": True},
            )
            self.assertEqual(res_f.status_code, 200)
            body_f = res_f.json()
            self.assertEqual(body_f["report"]["summary"]["valid_user_count"], 21)
            self.assertIn("executive_summary", body_f["ai_analysis"])

            res_u = client.post(
                "/api/v1/collect/user",
                json={"identifier": "tb.1.mock002", "with_ai": True},
            )
            self.assertEqual(res_u.status_code, 200)
            body_u = res_u.json()
            self.assertEqual(body_u["report"]["temporal_dynamics"]["total_collected_threads"], 2)
            self.assertIn("community_role", body_u["ai_analysis"])

            snaps = client.get("/api/v1/snapshots").json()
            self.assertEqual(len(snaps), 1)

            # Stored AI analysis is retrievable.
            sid = body_f["snapshot_id"]
            ai = client.get(f"/api/v1/snapshots/{sid}/ai")
            self.assertEqual(ai.status_code, 200)
            self.assertIn("executive_summary", ai.json())

            # Exports
            self.assertEqual(client.get(f"/api/v1/snapshots/{sid}/export?format=json").status_code, 200)
            self.assertEqual(client.get(f"/api/v1/snapshots/{sid}/export?format=csv").status_code, 200)
            self.assertEqual(client.get(f"/api/v1/snapshots/{sid}/export?format=gexf").status_code, 200)

            # Maintenance
            self.assertEqual(client.get("/api/v1/maintenance/cache").status_code, 200)
            self.assertEqual(client.post("/api/v1/maintenance/sql", json={"sql": "SELECT 1"}).status_code, 200)
            self.assertEqual(
                client.post("/api/v1/maintenance/sql", json={"sql": "DROP TABLE users"}).status_code, 400
            )
            self.assertEqual(client.get("/api/v1/maintenance/runs").status_code, 200)

            # OpenAPI must document every capability.
            spec = client.get("/openapi.json").json()
            paths = spec["paths"]
            for required in (
                "/api/v1/collect/forum",
                "/api/v1/collect/user",
                "/api/v1/collect/family",
                "/api/v1/collect/history/member-order",
                "/api/v1/collect/history/activity",
                "/api/v1/snapshots/{snapshot_id}/drilldown",
                "/api/v1/snapshots/{a}/compare/{b}",
                "/api/v1/snapshots/{snapshot_id}/export",
                "/api/v1/archive/search",
                "/api/v1/maintenance/sql",
            ):
                self.assertIn(required, paths)

    def test_cli_help(self) -> None:
        runner = CliRunner()
        res = runner.invoke(cli_main, ["--help"])
        self.assertEqual(res.exit_code, 0)
        for cmd in ("forum", "drilldown", "user", "compare", "export", "serve"):
            self.assertIn(cmd, res.output)


if __name__ == "__main__":
    unittest.main()
