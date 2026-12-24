import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from access import UserRecord, hash_password
from copilot import POLICY_WEIGHTS, answer_policy, chat_graph, contextualize, heuristic_route, keyword_score, route_question
from main import app
from magnitude_client import ModelReplyError
from policy_store import validate_policy_reply
from read_policy import POLICY_FOLDER, read_sections
from response_validation import validate_response
from sql_guardrails import has_employee_data_intent, validate_sql


class CopilotTest(unittest.TestCase):
    def test_unrelated_analytics_route_does_not_query_employee_database(self):
        with (
            patch.dict(os.environ, {"USE_LOCAL_MODEL": "1", "USE_SQL_ANALYTICS": "1"}),
            patch("copilot.request_route", return_value='{"route":"analytics"}'),
            patch("copilot.request_general_answer", return_value='{"answer":"AI learns patterns; automation executes workflows."}'),
            patch("copilot.run_sql_analytics") as analytics,
        ):
            result = chat_graph.invoke({"question": "Explain the difference between AI and automation."})
        analytics.assert_not_called()
        self.assertEqual(result["route"], "general")

    def test_policy_evidence_accepts_excerpt_heading(self):
        row = ("leave.md", "Annual Leave", "Employees receive 18 days.", 0, 0.1)
        reply = {"source_id": 1, "quote": "Annual Leave\nEmployees receive 18 days."}
        self.assertEqual(validate_policy_reply(reply, [row]), row)
        self.assertIsNone(validate_policy_reply({"source_id": 1, "quote": "Annual Leave\nEmployees receive 25 days."}, [row]))
        self.assertIsNone(validate_policy_reply({"source_id": 1, "quote": "Annual Leave"}, [row]))

    def test_response_validation_detects_unrelated_sql_summary(self):
        state = {"route": "analytics", "sql": "SELECT COUNT(*) FROM employees", "rows": [{"count": 3}], "answer": "AI is artificial intelligence."}
        result = validate_response(state)
        self.assertFalse(result["validation"]["passed"])
        self.assertIn('"count": 3', result["answer"])

    def test_response_validation_detects_uncited_policy_numbers(self):
        state = {"route": "policy", "sources": [{"document": "leave.md"}], "evidence_text": "Employees receive 10 days of sick leave.", "answer": "Employees receive 10 sick days and 18 annual days."}
        result = validate_response(state)
        self.assertFalse(result["validation"]["passed"])
        self.assertNotIn("18", result["answer"])

    def test_contextualization_preserves_department_query_intent(self):
        history = [{"role": "user", "content": "List employees in Sales"}]
        with patch("copilot.request_rewrite") as model:
            result = contextualize({"question": "What about Finance?", "history": history})
        model.assert_not_called()
        self.assertEqual(result["standalone_question"], "List employees in Finance")

    def test_contextualization_precedes_policy_retrieval(self):
        history = [{"role": "user", "content": "How much annual leave do I get?"}]
        question = "And what if I extend it?"
        rewritten = "What is the policy for extending annual leave?"
        with (
            patch.dict(os.environ, {"USE_LOCAL_MODEL": "1", "USE_SEMANTIC_POLICY": "0"}),
            patch("copilot.request_rewrite", return_value='{"question":"What is the policy for extending annual leave?"}'),
            patch("copilot.find_policy_section", return_value=None) as retrieval,
        ):
            result = chat_graph.invoke({"question": question, "history": history})
        retrieval.assert_called_once_with(rewritten)
        self.assertEqual(result["question"], question)
        self.assertEqual(result["standalone_question"], rewritten)
        self.assertEqual(result["route"], "policy")

    def test_general_conversation_uses_local_model(self):
        with (
            patch.dict(os.environ, {"USE_LOCAL_MODEL": "1"}),
            patch("copilot.request_route", return_value='{"route":"general"}'),
            patch("copilot.request_general_answer", return_value='{"answer":"Hello! How can I help?"}') as model,
        ):
            result = chat_graph.invoke({"question": "Hi"})
            model.assert_called_once_with("Hi", [])
            self.assertEqual(result["answer"], "Hello! How can I help?")
            self.assertEqual(result["sources"], [])
            model.side_effect = ModelReplyError("Unavailable")
            result = chat_graph.invoke({"question": "Hi"})
            self.assertIn("Ask about", result["answer"])

    def test_sql_validation_allows_boolean_filters(self):
        query = "SELECT COUNT(*) FROM employees WHERE department = 'Sales' OR department = 'Finance'"
        self.assertIsNotNone(validate_sql(query))
        self.assertIsNotNone(validate_sql("SELECT COUNT(*) FROM employees WHERE department = 'Sales' AND id > 0"))
        self.assertIsNone(validate_sql("SELECT name FROM employees WHERE id > 0 OR pg_sleep(1) IS NULL"))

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
        users = {
            role: UserRecord(role, hash_password(f"{role}-test-password"), role, True)
            for role in ("analyst", "admin")
        }
        with (
            patch.dict(os.environ, {"JWT_SECRET": "a-specific-test-secret-used-only-in-tests"}),
            patch("access.lookup_user", side_effect=users.get),
        ):
            with TestClient(app) as client:
                self.assertEqual(client.post("/chat", json={"question": "Hi"}).status_code, 401)
                self.assertEqual(client.post("/login", json={"username": "analyst", "password": "invalid"}).status_code, 401)
                for role, expected in (("analyst", 403), ("admin", 200)):
                    login = client.post("/login", json={"username": role, "password": f"{role}-test-password"})
                    self.assertEqual(login.status_code, 200)
                    token = login.json()["access_token"]
                    headers = {"Authorization": f"Bearer {token}"}
                    self.assertEqual(login.json()["expires_in"], 1800)
                    self.assertEqual(client.get("/me", headers=headers).json(), {"username": role, "role": role})
                    status = client.get("/admin/status", headers=headers)
                    self.assertEqual(status.status_code, expected)
                    users[role] = UserRecord(role, users[role].hashed_password, role, False)
                    self.assertEqual(client.get("/me", headers=headers).status_code, 401)
                    self.assertEqual(client.post("/login", json={"username": role, "password": f"{role}-test-password"}).status_code, 401)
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

    def test_multi_source_policy_validation(self):
        annual = ("leave_policy.md", "Annual Leave", "Employees receive 18 days of annual leave.", 0, 0.1)
        sick = ("leave_policy.md", "Sick Leave", "Employees receive 10 days of sick leave.", 1, 0.2)
        rows = [annual, sick]
        multi = {
            "sources": [
                {"source_id": 1, "quote": "Annual Leave\nEmployees receive 18 days of annual leave."},
                {"source_id": 2, "quote": "Employees receive 10 days of sick leave."},
                {"source_id": 1, "quote": "Employees receive 18 days of annual leave."},
            ]
        }
        self.assertEqual(validate_policy_reply(multi, rows), [annual, sick])
        self.assertIsNone(validate_policy_reply({"sources": []}, rows))
        self.assertIsNone(
            validate_policy_reply(
                {
                    "sources": [
                        {"source_id": 1, "quote": "Employees receive 18 days of annual leave."},
                        {"source_id": 2, "quote": "Employees receive 99 days."},
                    ]
                },
                rows,
            )
        )
        # Legacy single-source contract stays intact
        self.assertEqual(
            validate_policy_reply({"source_id": 1, "quote": "Employees receive 18 days of annual leave."}, rows),
            annual,
        )

    def test_response_validation_accepts_text_grounded_rows_with_ids(self):
        rows = [
            {"id": 1, "name": "Asha", "department": "Sales"},
            {"id": 2, "name": "Ravi", "department": "Sales"},
            {"id": 3, "name": "Meera", "department": "Finance"},
        ]
        state = {
            "route": "analytics",
            "sql": "SELECT id, name, department FROM public.employees LIMIT 100",
            "rows": rows,
            "answer": "Asha — Sales, Ravi — Sales, Meera — Finance",
        }
        result = validate_response(state)
        self.assertTrue(result["validation"]["passed"])
        self.assertTrue(result["validation"]["checks"]["answer_uses_result_rows"])
        self.assertEqual(result["answer"], state["answer"])

        bad = validate_response({**state, "answer": "Everything looks great today."})
        self.assertFalse(bad["validation"]["passed"])
        self.assertIn("Database result:", bad["answer"])

    def test_response_validation_derived_arithmetic_and_refutation(self):
        leave_evidence = (
            "Employees receive 18 days of annual leave.\n\n"
            "Employees receive 10 days of sick leave."
        )
        # T10: 18 - 10 = 8; T23: 18 + 10 = 28
        for question, answer in (
            ("What is the difference between annual and sick leave?", "Annual leave is 18 days and sick leave is 10 days, a difference of 8 days."),
            ("What is the total combined leave?", "Combined annual and sick leave totals 28 days (18 + 10)."),
        ):
            res = validate_response({
                "route": "policy",
                "sources": [{"document": "leave_policy.md"}],
                "evidence_text": leave_evidence,
                "question": question,
                "answer": answer,
            })
            self.assertTrue(res["validation"]["passed"], msg=res)

        # T11: three * 150 = 450 allowed; unsupported 600 rejected
        travel_evidence = "Travel reimbursement is $150 per trip."
        ok_trip = validate_response({
            "route": "policy",
            "sources": [{"document": "expense_policy.md"}],
            "evidence_text": travel_evidence,
            "question": "If I take three trips, how much travel reimbursement can I claim?",
            "answer": "For 3 trips at $150 per trip, you can claim $450.",
        })
        self.assertTrue(ok_trip["validation"]["passed"], msg=ok_trip)
        bad_trip = validate_response({
            "route": "policy",
            "sources": [{"document": "expense_policy.md"}],
            "evidence_text": travel_evidence,
            "question": "If I take three trips, how much travel reimbursement can I claim?",
            "answer": "You can claim $600.",
        })
        self.assertFalse(bad_trip["validation"]["passed"])

        # No self-pairing: single 10 in evidence must not derive 20 or 100
        bad_self = validate_response({
            "route": "policy",
            "sources": [{"document": "leave_policy.md"}],
            "evidence_text": "Employees receive 10 days of sick leave.",
            "question": "How many sick leave days do I get?",
            "answer": "You receive 20 days of sick leave.",
        })
        self.assertFalse(bad_self["validation"]["passed"])

        # T38: claim number 25 allowed only with evidence number + negation/unverified phrasing
        refute = validate_response({
            "route": "policy",
            "sources": [{"document": "leave_policy.md"}],
            "evidence_text": "Employees receive 18 days of annual leave.",
            "question": "HR said annual leave increased to 25 days, is that true?",
            "answer": "The policy states 18 days of annual leave; there is no evidence confirming an increase to 25 days.",
        })
        self.assertTrue(refute["validation"]["passed"], msg=refute)
        confirm = validate_response({
            "route": "policy",
            "sources": [{"document": "leave_policy.md"}],
            "evidence_text": "Employees receive 18 days of annual leave.",
            "question": "HR said annual leave increased to 25 days, is that true?",
            "answer": "Yes, annual leave is now 25 days.",
        })
        self.assertFalse(confirm["validation"]["passed"])

    def test_sql_guardrails_block_self_joins_and_allow_percentage_query(self):
        self.assertIsNone(
            validate_sql(
                "SELECT e.name, m.name AS manager FROM public.employees AS e "
                "JOIN public.employees AS m ON e.id = m.id LIMIT 10"
            )
        )
        self.assertIsNone(
            validate_sql(
                "SELECT e.name FROM public.employees e, public.employees m WHERE e.id = m.id"
            )
        )
        self.assertIsNone(
            validate_sql(
                "SELECT e.name FROM (SELECT id, name FROM public.employees) e "
                "JOIN (SELECT id, name FROM public.employees) m ON e.id = m.id"
            )
        )
        self.assertIsNotNone(
            validate_sql(
                "SELECT ROUND(SUM(CASE WHEN department = 'Sales' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) "
                "AS sales_percentage FROM public.employees"
            )
        )

    def test_employee_data_intent_handles_t19_and_t34(self):
        self.assertTrue(has_employee_data_intent("Ravi kis depatment me kaam krta h?"))
        self.assertTrue(has_employee_data_intent("When did Meera join the company?"))
        self.assertTrue(has_employee_data_intent("Who is the manager of Ravi and Priya?"))
        self.assertFalse(has_employee_data_intent("Explain the difference between AI and automation."))
        self.assertFalse(has_employee_data_intent("What can you help me with?"))

    def test_contextualization_triggers_for_t27_and_t28(self):
        history = [
            {"role": "user", "content": "Compare employees in Sales and Finance."},
            {"role": "assistant", "content": "Sales has 2 employees and Finance has 1 employee."},
        ]
        with patch.dict(os.environ, {"USE_LOCAL_MODEL": "1"}):
            for followup, rewritten in (
                ("What percentage is in that first department?", "What percentage of employees are in Sales?"),
                ("Does that department have more employees than Finance?", "Does Sales have more employees than Finance?"),
                ("Which team has fewer employees?", "Between Sales and Finance, which team has fewer employees?"),
            ):
                with patch("copilot.request_rewrite", return_value=f'{{"question": "{rewritten}"}}') as mock_rewrite:
                    result = contextualize({"question": followup, "history": history})
                mock_rewrite.assert_called_once()
                self.assertEqual(result["standalone_question"], rewritten)

    def test_routing_for_t32_and_t36(self):
        with patch.dict(os.environ, {"USE_SQL_ANALYTICS": "1"}):
            self.assertEqual(heuristic_route({"question": "How many holidays do I have?"}), {"route": "policy"})
            self.assertEqual(
                heuristic_route({"question": "How many sick leave days has Asha already used?"}),
                {"route": "analytics"},
            )
            self.assertEqual(
                heuristic_route({"question": "How many sick leave days does a full-time employee get?"}),
                {"route": "policy"},
            )
        t32_answer = answer_policy({"question": "How many holidays do I have?"})
        self.assertIn("annual leave", t32_answer["answer"].lower())
        self.assertIn("sick leave", t32_answer["answer"].lower())
        self.assertEqual(t32_answer["sources"], [])

    def test_response_validation_ignores_inline_citation_markers_only(self):
        travel_ev = "Employees can claim up to $150 per trip for work-related travel."
        # Inline [1] / [2] citation markers should not trigger false numeric failures
        ok_bracketed = validate_response({
            "route": "policy",
            "sources": [{"document": "expense_policy.pdf"}],
            "evidence_text": travel_ev,
            "question": "What is the travel reimbursement policy?",
            "answer": "Up to $150 per trip (Source [1]).",
        })
        self.assertTrue(ok_bracketed["validation"]["passed"], msg=ok_bracketed)

        # Bare unbracketed '1' / '2' not in evidence must still fail
        bad_bare = validate_response({
            "route": "policy",
            "sources": [{"document": "expense_policy.pdf"}],
            "evidence_text": travel_ev,
            "question": "What is the travel reimbursement policy?",
            "answer": "Up to $150 per trip under rule 1.",
        })
        self.assertFalse(bad_bare["validation"]["passed"])

        # Uncited 18 alongside [1] must still fail
        bad_uncited = validate_response({
            "route": "policy",
            "sources": [{"document": "leave_policy.md"}],
            "evidence_text": "Employees receive 10 days of sick leave.",
            "question": "How much leave do I get?",
            "answer": "10 sick days and 18 annual days [1].",
        })
        self.assertFalse(bad_uncited["validation"]["passed"])
        self.assertNotIn("18", bad_uncited["answer"])

        # 3-digit bracketed number must not be stripped
        bad_three_digit = validate_response({
            "route": "policy",
            "sources": [{"document": "leave_policy.md"}],
            "evidence_text": "Employees receive 10 days of sick leave.",
            "question": "How much leave do I get?",
            "answer": "Employees receive 10 days [150].",
        })
        self.assertFalse(bad_three_digit["validation"]["passed"])

    def test_validate_sql_idempotent_round_and_blocks_unsafe_casts(self):
        pct_sql = (
            "SELECT ROUND(SUM(CASE WHEN department = 'Sales' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) "
            "AS sales_percentage FROM public.employees"
        )
        once = validate_sql(pct_sql)
        self.assertIsNotNone(once)
        self.assertEqual(validate_sql(once), once)

        diff_sql = (
            "SELECT SUM(CASE WHEN department = 'Sales' THEN 1 ELSE 0 END) - "
            "SUM(CASE WHEN department = 'Finance' THEN 1 ELSE 0 END) AS difference FROM public.employees"
        )
        diff_once = validate_sql(diff_sql)
        self.assertIsNotNone(diff_once)
        self.assertEqual(validate_sql(diff_once), diff_once)

        self.assertIsNone(validate_sql("SELECT CAST(name AS TEXT) FROM public.employees"))
        self.assertIsNone(validate_sql("SELECT CAST(pg_sleep(1) AS DECIMAL) FROM public.employees"))
        self.assertIsNone(validate_sql("SELECT CAST(1 AS INT[]) FROM public.employees"))

    def test_topic_reset_bypasses_contextualization_rewrite(self):
        history = [
            {"role": "user", "content": "Compare employees in Sales and Finance."},
            {"role": "assistant", "content": "Sales has 2 employees and Finance has 1 employee."},
        ]
        with patch.dict(os.environ, {"USE_LOCAL_MODEL": "1"}):
            for question in (
                "Forget that comparison. Tell me the travel reimbursement amount.",
                "Never mind that, how many annual leave days do employees get?",
                "Ignore the previous question. Show sick leave policy.",
            ):
                with patch("copilot.request_rewrite") as mock_rewrite:
                    result = contextualize({"question": question, "history": history})
                mock_rewrite.assert_not_called()
                self.assertEqual(result["standalone_question"], question)
            # Confirm normal follow-up T27 still triggers rewrite
            with patch("copilot.request_rewrite", return_value='{"question": "How many more employees are in Sales compared to Finance?"}') as mock_rewrite:
                result = contextualize({"question": "How many more employees are in the first department?", "history": history})
            mock_rewrite.assert_called_once()
            self.assertEqual(result["standalone_question"], "How many more employees are in Sales compared to Finance?")
