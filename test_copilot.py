import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from copilot import chat_graph
from main import app
from read_policy import POLICY_FOLDER, read_sections


class CopilotTest(unittest.TestCase):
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
