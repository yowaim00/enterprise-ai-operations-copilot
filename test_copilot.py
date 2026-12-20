import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from copilot import POLICY_WEIGHTS, chat_graph, heuristic_route, keyword_score, route_question
from main import app
from read_policy import POLICY_FOLDER, read_sections


class CopilotTest(unittest.TestCase):
    def test_weighted_heuristic(self):
        self.assertEqual(keyword_score("annual leave policy kya hai?", POLICY_WEIGHTS), 6)
        self.assertEqual(heuristic_route({"question": "What are the rules for working remotely?"}), {"route": "policy"})
        self.assertEqual(heuristic_route({"question": "Sales employee kitne?"}), {"route": "analytics", "department": "Sales"})
        self.assertIsNone(heuristic_route({"question": "Sales leave?"}))

    def test_model_analytics_resolves_department(self):
        question = "Finance team size?"
        with (
            patch.dict(os.environ, {"USE_LOCAL_MODEL": "1"}),
            patch("copilot.request_route", return_value='{"route": "analytics"}'),
            patch("copilot.request_reply", return_value='{"department": "Finance"}') as model,
        ):
            result = route_question({"question": question})

        model.assert_called_once_with(question)
        self.assertEqual(result, {"route": "analytics", "department": "Finance", "route_method": "llm"})

    def test_policy_routes_before_analytics(self):
        section = read_sections(POLICY_FOLDER / "leave_policy.md")[0]
        with patch("copilot.find_policy_section", return_value=section), patch("copilot.count_employees") as count:
            result = chat_graph.invoke({"question": "Sales annual leave policy kya hai?"})

        count.assert_not_called()
        self.assertEqual(result["route"], "policy")
        self.assertIn("18 days", result["answer"])
        self.assertEqual(result["sources"], [{"document": "leave_policy.md", "section": "Annual Leave"}])

    def test_follow_up_uses_previous_analytics_turn(self):
        with patch("copilot.count_employees", return_value=1) as count:
            result = chat_graph.invoke({"question": "What about Finance?", "previous_department": "Sales"})

        count.assert_called_once_with("Finance")
        self.assertEqual(result["answer"], "Finance headcount: 1")

    def test_analytics_accepts_only_known_departments(self):
        with patch.dict(os.environ, {"USE_LOCAL_MODEL": "0"}), patch("copilot.count_employees") as count:
            result = chat_graph.invoke({"question": "How many employees in HR?"})

        count.assert_not_called()
        self.assertEqual(result["route"], "general")
        self.assertEqual(result["route_method"], "fallback")

    def test_dynamic_analytics_comparison(self):
        question = "Compare the number of employees in each department."
        rows = [{"department": "Sales", "employee_count": 2}, {"department": "Finance", "employee_count": 1}]
        sql = "SELECT department, COUNT(*) AS employee_count FROM public.employees GROUP BY department LIMIT 100"
        with (
            patch.dict(os.environ, {"USE_SQL_ANALYTICS": "1", "USE_LOCAL_MODEL": "0"}),
            patch("copilot.run_sql_analytics", return_value={"answer": "Sales 2, Finance 1", "rows": rows, "sql": sql, "executed": True}) as analytics,
        ):
            result = chat_graph.invoke({"question": question})
        analytics.assert_called_once_with(question)
        self.assertEqual(result["route"], "analytics")
        self.assertEqual(result["route_method"], "heuristic")
        self.assertEqual(result["rows"], rows)
        self.assertEqual(result["sql"], sql)

    def test_dynamic_analytics_blocks_write_before_model(self):
        with (
            patch.dict(os.environ, {"USE_SQL_ANALYTICS": "1", "USE_LOCAL_MODEL": "1"}),
            patch("copilot.request_route") as router,
            patch("sql_analytics.request_sql") as model,
        ):
            result = chat_graph.invoke({"question": "Delete all employees"})
        router.assert_not_called()
        model.assert_not_called()
        self.assertEqual(result["answer"], "Only read-only SQL operations are supported.")
        self.assertEqual(result["rows"], [])
        self.assertIsNone(result["sql"])

    def test_auth_and_admin_access(self):
        with patch.dict(os.environ, {
            "JWT_SECRET": "a-specific-test-secret-used-only-in-tests",
            "ANALYST_PASSWORD": "analyst-test-password",
            "ADMIN_PASSWORD": "admin-test-password",
        }):
            with TestClient(app) as client:
                self.assertEqual(client.post("/chat", json={"question": "Hi"}).status_code, 401)
                self.assertEqual(client.post("/login", json={"username": "analyst", "password": "invalid"}).status_code, 401)
                for role, expected in (("analyst", 403), ("admin", 200)):
                    login = client.post("/login", json={"username": role, "password": f"{role}-test-password"})
                    self.assertEqual(login.status_code, 200)
                    token = login.json()["access_token"]
                    status = client.get("/admin/status", headers={"Authorization": f"Bearer {token}"})
                    self.assertEqual(status.status_code, expected)
    def test_hybrid_routing(self):
        with patch.dict(os.environ, {"USE_LOCAL_MODEL": "1"}):
            with patch("copilot.request_route",
                       return_value='{"route": "policy"}') as model:

                result = route_question({
                    "question": "Annual leave kitni milti hai?"
                })
                self.assertEqual(result["route"], "policy")
                self.assertEqual(result["route_method"], "heuristic")
                model.assert_not_called()

                question = "What is the daily meal allowance?"
                result = route_question({"question": question})

                self.assertEqual(result["route"], "policy")
                self.assertEqual(result["route_method"], "llm")
                model.assert_called_once_with(question)
