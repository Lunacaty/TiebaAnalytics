"""REST API coverage: every CLI capability must be reachable over HTTP."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from fastapi.testclient import TestClient

from tieba_analytics.api.app import create_app
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig

from tests.mock_aiotieba import MockAioTiebaClient


def _cfg(tmp: Path, token: str = "") -> AppConfig:
    return AppConfig(
        tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0),
        llm=LLMConfig(provider="offline"),
        db_path=tmp / "api.db",
        output_dir=tmp / "out",
        api_token=token,
    )


class TestApiSurface(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.client = TestClient(create_app(_cfg(self.tmp), client_factory=MockAioTiebaClient))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_root_is_json_not_html(self) -> None:
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.headers["content-type"].startswith("application/json"))
        body = res.json()
        self.assertEqual(body["docs"], "/docs")
        self.assertTrue(any("/api/v1/collect/forum" in e for e in body["endpoints"]))

    def test_openapi_documents_all_capabilities(self) -> None:
        spec = self.client.get("/openapi.json").json()
        paths = spec["paths"]
        expected = {
            "forum": "/api/v1/collect/forum",
            "user": "/api/v1/collect/user",
            "family": "/api/v1/collect/family",
            "member history": "/api/v1/collect/history/member-order",
            "activity history": "/api/v1/collect/history/activity",
            "drilldown": "/api/v1/snapshots/{snapshot_id}/drilldown",
            "compare": "/api/v1/snapshots/{a}/compare/{b}",
            "export": "/api/v1/snapshots/{snapshot_id}/export",
            "snapshot ai": "/api/v1/snapshots/{snapshot_id}/ai",
            "archive search": "/api/v1/archive/search",
            "archive sql": "/api/v1/maintenance/sql",
            "runs": "/api/v1/maintenance/runs",
            "cache": "/api/v1/maintenance/cache",
            "fts": "/api/v1/maintenance/fts/rebuild",
            "vacuum": "/api/v1/maintenance/vacuum",
        }
        for label, path in expected.items():
            self.assertIn(path, paths, f"{label} endpoint missing")
        # Tags must be declared so /docs groups them.
        self.assertEqual(
            {t["name"] for t in spec["tags"]},
            {"meta", "collect", "snapshots", "archive", "maintenance"},
        )

    def test_family_endpoint(self) -> None:
        res = self.client.post(
            "/api/v1/collect/family",
            json={
                "center_forum": "显卡",
                "forums": ["图拉丁"],
                "pages": 1,
                "sample_per_forum": 100,
                "level_valid": 1,
                "axes": ["图拉丁"],
            },
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIn("图拉丁", body["forums"])
        self.assertIn("axes", body)
        self.assertIn("centrifugality", body)

    def test_family_requires_two_forums(self) -> None:
        res = self.client.post(
            "/api/v1/collect/family", json={"center_forum": "显卡", "pages": 1}
        )
        self.assertEqual(res.status_code, 400)

    def test_activity_history_endpoint(self) -> None:
        res = self.client.post(
            "/api/v1/collect/history/activity",
            json={
                "forum_name": "显卡",
                "start": "2023-01-01",
                "end": "2023-12-31",
                "segments": 2,
                "max_pages": 2,
                "max_threads": 20,
                "sample_per_period": 50,
            },
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["periods"]), 2)
        self.assertIn("report", body)

    def test_activity_history_rejects_bad_dates(self) -> None:
        res = self.client.post(
            "/api/v1/collect/history/activity",
            json={"forum_name": "显卡", "start": "2024-01-01", "end": "2023-01-01"},
        )
        self.assertEqual(res.status_code, 400)

    def test_member_history_endpoint(self) -> None:
        res = self.client.post(
            "/api/v1/collect/history/member-order",
            json={"forum_name": "显卡", "cohorts": 2, "max_pages": 1, "sample_per_cohort": 5},
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("report", res.json())

    def test_drilldown_and_export(self) -> None:
        created = self.client.post(
            "/api/v1/collect/forum",
            json={"forum_name": "显卡", "pages": 1, "with_ai": False},
        ).json()
        sid = created["snapshot_id"]

        res = self.client.post(
            f"/api/v1/snapshots/{sid}/drilldown",
            json={"sub_forum_name": "图拉丁", "level_valid": 1, "save": False},
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["saved"])

        for fmt in ("json", "csv", "gexf"):
            r = self.client.get(f"/api/v1/snapshots/{sid}/export", params={"format": fmt})
            self.assertEqual(r.status_code, 200, fmt)
            self.assertGreater(len(r.content), 0)

    def test_missing_snapshot_is_404(self) -> None:
        self.assertEqual(self.client.get("/api/v1/snapshots/nope").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/snapshots/nope/export").status_code, 404)

    def test_maintenance_endpoints(self) -> None:
        self.assertEqual(self.client.get("/api/v1/maintenance/runs").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/maintenance/cache").status_code, 200)
        ok = self.client.post("/api/v1/maintenance/sql", json={"sql": "SELECT 1 AS x"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["rows"][0]["x"], 1)
        bad = self.client.post("/api/v1/maintenance/sql", json={"sql": "DELETE FROM users"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.delete("/api/v1/maintenance/runs/nope").status_code, 404)
        self.assertEqual(self.client.delete("/api/v1/maintenance/cache/nope").status_code, 404)

    def test_legacy_aliases_still_work(self) -> None:
        res = self.client.post(
            "/api/v1/forums/analyze",
            json={"forum_name": "显卡", "pages": 1, "with_ai": False},
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("report", res.json())


class TestApiToken(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(_cfg(Path(self._tmp.name), token="s3cret")))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_public_paths_open(self) -> None:
        for path in ("/health", "/", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_protected_paths_require_token(self) -> None:
        self.assertEqual(self.client.get("/api/v1/archive/stats").status_code, 401)
        # Scheme name is case-insensitive per RFC 7235.
        ok = self.client.get(
            "/api/v1/archive/stats", headers={"Authorization": "bearer s3cret"}
        )
        self.assertEqual(ok.status_code, 200)
        wrong = self.client.get(
            "/api/v1/archive/stats", headers={"Authorization": "Bearer nope"}
        )
        self.assertEqual(wrong.status_code, 401)


if __name__ == "__main__":
    unittest.main()
