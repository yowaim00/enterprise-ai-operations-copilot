import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from redis import RedisError

import audit_store
import db_pool
import main
from access import Principal, current_user
from session_store import SessionStore, history_key, memory_key, state_key


class Phase1PlatformTest(unittest.TestCase):
    def tearDown(self):
        main.app.dependency_overrides.clear()
        db_pool.close_pool()

    def test_db_pool_restores_row_factory(self):
        fake_conn = MagicMock()
        fake_conn.row_factory = "original_factory"
        fake_pool = MagicMock()
        fake_pool.connection.return_value.__enter__.return_value = fake_conn

        with patch("db_pool.init_pool", return_value=fake_pool):
            with db_pool.get_connection(row_factory="dict_factory") as conn:
                self.assertEqual(conn.row_factory, "dict_factory")

        self.assertEqual(fake_conn.row_factory, "original_factory")

    def test_rate_limiter_allows_blocks_and_fails_open(self):
        store = SessionStore()
        fake_client = MagicMock()
        fake_pipe = fake_client.pipeline.return_value.__enter__.return_value
        store.client = fake_client

        fake_pipe.execute.return_value = [1, True]
        allowed, remaining, reset = store.check_rate_limit("analyst", 3)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 2)
        self.assertGreaterEqual(reset, 1)

        fake_pipe.execute.return_value = [4, True]
        allowed, remaining, reset = store.check_rate_limit("analyst", 3)
        self.assertFalse(allowed)
        self.assertEqual(remaining, 0)
        self.assertGreaterEqual(reset, 1)

        fake_pipe.execute.side_effect = RedisError("down")
        allowed, remaining, _ = store.check_rate_limit("analyst", 3)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 3)

        self.assertEqual(store.check_rate_limit("analyst", 0)[:2], (True, 0))

    def test_clear_session_deletes_only_caller_keys(self):
        sid = uuid4()
        store = SessionStore()
        store.client = MagicMock()

        store.clear_session("analyst", sid)
        store.client.delete.assert_called_once_with(
            memory_key("analyst", sid),
            history_key("analyst", sid),
            state_key("analyst", sid),
        )

    def test_chat_rate_limit_429_and_headers_and_audit(self):
        main.app.dependency_overrides[current_user] = lambda: Principal(username="analyst", role="analyst")
        client = TestClient(main.app)

        fake_store = MagicMock()
        fake_store.check_rate_limit.return_value = (False, 0, 17)
        with patch("main.SessionStore", return_value=fake_store), patch("main.audit_store.record_turn") as audit:
            blocked = client.post("/chat", json={"question": "Sales headcount?"})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.headers["Retry-After"], "17")
        self.assertEqual(blocked.headers["X-RateLimit-Remaining"], "0")
        audit.assert_not_called()

        fake_store = MagicMock()
        fake_store.check_rate_limit.return_value = (True, 29, 40)
        fake_store.get.return_value = None
        fake_store.history.return_value = []
        result = {
            "answer": "Sales headcount: 2",
            "route": "analytics",
            "route_method": "heuristic",
            "standalone_question": "Sales headcount?",
            "sources": [],
            "sql": None,
            "rows": [],
            "tool_calls": [],
            "validation": {"passed": True, "checks": {"non_empty": True}, "warnings": []},
        }
        with (
            patch("main.SessionStore", return_value=fake_store),
            patch("main.chat_graph.invoke", return_value=result),
            patch("main.audit_store.record_turn", return_value=True) as audit,
            patch.dict("os.environ", {"USE_TOOL_AGENT": "0", "RATE_LIMIT_PER_MINUTE": "30"}),
        ):
            ok = client.post("/chat", json={"question": "Sales headcount?"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.headers["X-RateLimit-Limit"], "30")
        self.assertEqual(ok.headers["X-RateLimit-Remaining"], "29")
        audit.assert_called_once()
        self.assertEqual(audit.call_args.kwargs["username"], "analyst")
        self.assertEqual(audit.call_args.kwargs["route"], "analytics")

    def test_delete_chat_session_clears_only_authenticated_user(self):
        sid = uuid4()
        main.app.dependency_overrides[current_user] = lambda: Principal(username="analyst", role="analyst")
        client = TestClient(main.app)
        fake_store = MagicMock()
        with patch("main.SessionStore", return_value=fake_store):
            resp = client.delete(f"/chat/{sid}")
        self.assertEqual(resp.status_code, 204)
        fake_store.clear_session.assert_called_once_with("analyst", sid)

    def test_audit_store_inserts_blocks_cross_user_and_degrades(self):
        sid = uuid4()
        conn = MagicMock()
        conn.execute.return_value.fetchone.side_effect = [None, ("analyst",)]
        with patch("audit_store.get_connection") as get_conn:
            get_conn.return_value.__enter__.return_value = conn
            ok = audit_store.record_turn(
                session_id=sid,
                username="analyst",
                question="hi",
                answer="hello",
                route="general",
                route_method="heuristic",
                cached=False,
                latency_ms=12,
            )
        self.assertTrue(ok)
        self.assertTrue(any("INSERT INTO audit.messages" in str(c.args[0]) for c in conn.execute.call_args_list))

        mismatch_conn = MagicMock()
        mismatch_conn.execute.return_value.fetchone.return_value = ("admin",)
        with patch("audit_store.get_connection") as get_conn:
            get_conn.return_value.__enter__.return_value = mismatch_conn
            ok = audit_store.record_turn(
                session_id=sid,
                username="analyst",
                question="hijack",
                answer="no",
                route="general",
                route_method="heuristic",
                cached=False,
                latency_ms=5,
            )
        self.assertFalse(ok)
        self.assertFalse(
            any("INSERT INTO audit.messages" in str(c.args[0]) for c in mismatch_conn.execute.call_args_list)
        )

        with patch("audit_store.get_connection", side_effect=psycopg.OperationalError("down")):
            self.assertFalse(
                audit_store.record_turn(
                    session_id=sid,
                    username="analyst",
                    question="hi",
                    answer="hello",
                    route="general",
                    route_method="heuristic",
                    cached=False,
                    latency_ms=1,
                )
            )
