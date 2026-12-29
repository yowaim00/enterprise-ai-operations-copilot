import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import yaml
from fastapi.testclient import TestClient

import main
import magnitude_client
import policy_store
from access import Principal, current_user

ROOT = Path(__file__).resolve().parent


class Phase3ObservabilityTest(unittest.TestCase):
    def tearDown(self):
        main.app.dependency_overrides.clear()

    def test_http_middleware_uses_route_templates_and_exposes_metrics(self):
        main.app.dependency_overrides[current_user] = lambda: Principal(username="analyst", role="analyst")
        client = TestClient(main.app)
        sid = uuid4()
        fake_store = MagicMock()
        fake_store.history.return_value = []
        with patch("main.SessionStore", return_value=fake_store):
            resp = client.get(f"/chat/{sid}/history")
        self.assertEqual(resp.status_code, 200)

        metrics_text = client.get("/metrics").text
        self.assertIn('path="/chat/{session_id}/history"', metrics_text)
        self.assertNotIn(str(sid), metrics_text)
        for name in (
            "ops_http_requests_total",
            "ops_http_request_duration_seconds",
            "ops_agent_route_total",
            "ops_guardrail_blocks_total",
            "ops_llm_requests_total",
            "ops_llm_request_duration_seconds",
            "ops_rag_requests_total",
            "ops_rag_top_score",
            "ops_sql_queries_total",
            "ops_sql_query_duration_seconds",
            "ops_cache_hits_total",
            "ops_cache_misses_total",
        ):
            self.assertIn(name, metrics_text)

    def test_rag_metrics_record_similarity_score_and_topic_exclusion(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            ("leave_policy.md", "Sick Leave", "10 paid days.", 0, 0.25),
        ]
        with patch("embeddings.embed_query", return_value=[0.1]):
            rows = policy_store.retrieve_semantic_sections("sick leave", conn)
            excluded = policy_store.retrieve_semantic_sections("parking policy", conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(excluded, [])

        metrics_text = TestClient(main.app).get("/metrics").text
        self.assertIn('ops_rag_requests_total{outcome="answered"}', metrics_text)
        self.assertIn('ops_rag_requests_total{outcome="topic_excluded"}', metrics_text)
        self.assertIn("ops_rag_top_score_count", metrics_text)

    def test_llm_metrics_record_ok_and_timeout(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        with patch("magnitude_client.httpx2.post", return_value=fake_resp):
            magnitude_client._post_chat_completion(
                [{"role": "user", "content": "hi"}],
                {"type": "object"},
                "obs_test_task",
                32,
            )
        metrics_text = TestClient(main.app).get("/metrics").text
        self.assertIn('ops_llm_requests_total{status="ok",task="obs_test_task"}', metrics_text)

    def test_monitoring_config_files_are_valid_and_match_metrics(self):
        prom = yaml.safe_load((ROOT / "monitoring/prometheus/prometheus.yml").read_text(encoding="utf-8"))
        self.assertEqual(prom["scrape_configs"][0]["metrics_path"], "/metrics")

        alerts = yaml.safe_load((ROOT / "monitoring/prometheus/alerts.yml").read_text(encoding="utf-8"))
        rules = alerts["groups"][0]["rules"]
        self.assertEqual(len(rules), 6)
        alert_text = json.dumps(rules)
        for metric in ("ops_http_requests_total", "ops_llm_requests_total", "ops_rag_top_score_bucket", "ops_guardrail_blocks_total"):
            self.assertIn(metric, alert_text)

        dashboard = json.loads((ROOT / "monitoring/grafana/dashboards/ops-copilot.json").read_text(encoding="utf-8"))
        self.assertEqual(len(dashboard["panels"]), 16)
