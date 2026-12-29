import os
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from access import UserRecord, hash_password
import agent_loop
import agent_tools
from copilot import POLICY_WEIGHTS, answer_policy, chat_graph, contextualize, heuristic_route, keyword_score, route_question
from main import app
from magnitude_client import ModelJSONError, ModelReplyError, ModelTimeoutError
from policy_store import validate_policy_reply
from read_policy import POLICY_FOLDER, read_sections
from response_validation import validate_response
from session_store import SessionStore, state_key
from sql_analytics import _check_unavailable_attribute, _headcount_comparison, run_sql_analytics
from sql_guardrails import has_employee_data_intent, is_hypothetical_question, is_write_request, validate_sql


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
        self.assertEqual(result["answer"], "The count is 3.")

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

    def test_headcount_comparison_uses_database_counts(self):
        sql = "SELECT department, COUNT(*) AS headcount FROM public.employees GROUP BY department"
        with (
            patch.dict(os.environ, {"USE_SQL_ANALYTICS": "1", "USE_LOCAL_MODEL": "0"}),
            patch("sql_analytics.request_sql", return_value='{"sql":"' + sql + '"}'),
            patch("sql_analytics.execute_read_only_query") as database,
            patch("magnitude_client.request_sql_answer") as summarize,
        ):
            for sales, finance, expected in (
                (2, 1, "Sales has 1 more employee than Finance."),
                (3, 8, "Finance has 5 more employees than Sales."),
                (4, 4, "Both departments have the same headcount."),
            ):
                with self.subTest(sales=sales, finance=finance):
                    database.return_value = [
                        {"department": "Finance", "headcount": finance},
                        {"department": "Sales", "headcount": sales},
                    ]
                    result = chat_graph.invoke({"question": "Compare the employee headcount of Sales and Finance."})
                    self.assertIn(expected, result["answer"])
                    self.assertTrue(result["validation"]["passed"])
            summarize.assert_not_called()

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
        self.assertIn("Meera (Finance)", bad["answer"])
        self.assertNotIn("{", bad["answer"])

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


class Phase2ToolAgentTest(unittest.TestCase):
    SAMPLE_EMPLOYEES = [
        {"id": 1, "name": "Asha", "department": "Sales"},
        {"id": 2, "name": "Ravi", "department": "Sales"},
        {"id": 3, "name": "Meera", "department": "Finance"},
    ]

    def _mock_fetch_employees(
        self,
        department=None,
        name=None,
        exclude_names=None,
        exclude_departments=None,
        name_prefix=None,
    ):
        rows = list(self.SAMPLE_EMPLOYEES)
        if department:
            rows = [r for r in rows if r["department"].lower() == department.lower()]
        if name:
            rows = [r for r in rows if r["name"].lower() == name.lower()]
        if exclude_names:
            excluded = {n.lower() for n in exclude_names}
            rows = [r for r in rows if r["name"].lower() not in excluded]
        if exclude_departments:
            excluded = {d.lower() for d in exclude_departments}
            rows = [r for r in rows if r["department"].lower() not in excluded]
        if name_prefix:
            pref = name_prefix.lower()
            rows = [r for r in rows if r["name"].lower().startswith(pref)]
        return rows

    def _mock_dept_counts(self):
        return [
            {"department": "Finance", "count": 1},
            {"department": "Sales", "count": 2},
        ]

    def test_agent_tools_get_employees_missing_and_prefix_fraction(self):
        with patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees):
            missing = agent_tools.execute_tool("get_employees", {"name": "Priya"})
            self.assertTrue(missing["ok"])
            self.assertEqual(missing["rows"], [])
            self.assertEqual(missing["data"]["count"], 0)
            self.assertFalse(missing["data"]["found"])
            self.assertIn("does not prove", missing["data"]["note"].lower())

            sales_a = agent_tools.execute_tool(
                "get_employees", {"department": "Sales", "name_prefix": "A"}
            )
            self.assertTrue(sales_a["ok"])
            self.assertEqual([r["name"] for r in sales_a["rows"]], ["Asha"])
            self.assertEqual(sales_a["data"]["matched_fraction"], "1/2")
            self.assertEqual(sales_a["data"]["matched_fraction_pct"], 50.0)
            self.assertEqual(sales_a["data"]["fraction_of_total"], "1/3")

    def test_agent_tools_get_headcount_comparison_and_zero_row_dept(self):
        with (
            patch("agent_tools.database.fetch_department_counts", side_effect=self._mock_dept_counts),
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
        ):
            comp = agent_tools.execute_tool("get_headcount", {"departments": ["Sales", "Finance"]})
            self.assertTrue(comp["ok"])
            self.assertEqual(comp["data"]["higher"], "Sales")
            self.assertEqual(comp["data"]["lower"], "Finance")
            self.assertEqual(comp["data"]["difference"], 1)
            self.assertEqual(comp["data"]["pct_more_over_lower"], 100.0)
            self.assertEqual(comp["data"]["pct_smaller_than_higher"], 50.0)
            self.assertEqual(comp["data"]["ratio"], "2:1")

            hr = agent_tools.execute_tool("get_headcount", {"departments": ["HR"]})
            self.assertTrue(hr["ok"])
            self.assertEqual(hr["data"]["counts"], {"HR": 0})
            self.assertIn("does not prove", hr["summary"].lower())

    def test_agent_tools_simulate_headcount_change_q02_and_q27(self):
        with patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees):
            q02 = agent_tools.execute_tool(
                "simulate_headcount_change",
                {"move_from": "Sales", "move_to": "Finance", "move_count": 1},
            )
            self.assertTrue(q02["ok"])
            self.assertTrue(q02["data"]["hypothetical"])
            self.assertFalse(q02["data"]["db_modified"])
            self.assertEqual(q02["data"]["actual"]["shares_pct"]["Finance"], 33.33)
            self.assertEqual(q02["data"]["hypothetical_result"]["shares_pct"]["Finance"], 66.67)

            q27 = agent_tools.execute_tool(
                "simulate_headcount_change",
                {"add_to": "Sales", "add_count": 2},
            )
            self.assertTrue(q27["ok"])
            self.assertFalse(q27["data"]["db_modified"])
            self.assertEqual(q27["data"]["actual"]["ordered_ratio"], "2:1")
            self.assertEqual(q27["data"]["hypothetical_result"]["ordered_ratio"], "4:1")

    def test_agent_tools_calculate_safe_and_rejects_unsafe_or_div0(self):
        ok = agent_tools.execute_tool("calculate", {"expression": "round((1 / 3) * 100, 2)"})
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["data"]["result"], 33.33)

        for bad_expr in (
            "1 / 0",
            "2 ** 1000",
            "__import__('os').system('echo hi')",
            "open('secret').read()",
        ):
            with self.subTest(expr=bad_expr):
                res = agent_tools.execute_tool("calculate", {"expression": bad_expr})
                self.assertFalse(res["ok"])

    def test_agent_tools_evaluate_capped_claims_q06_and_q08(self):
        q06 = agent_tools.execute_tool(
            "evaluate_capped_claims",
            {"claims": [90, 210, 150], "cap_per_unit": 150, "unit": "per_trip"},
        )
        self.assertTrue(q06["ok"])
        self.assertEqual(q06["data"]["claimed_total"], 450)
        self.assertEqual(q06["data"]["capped_claims"], [90, 150, 150])
        self.assertEqual(q06["data"]["max_reimbursable_total"], 390)
        self.assertEqual(q06["data"]["amount_over_limit"], 60)

        q08 = agent_tools.execute_tool(
            "evaluate_capped_claims",
            {"claims": [80, 60], "cap_per_unit": 100, "unit": "per_year"},
        )
        self.assertTrue(q08["ok"])
        self.assertEqual(q08["data"]["claimed_total"], 140)
        self.assertEqual(q08["data"]["capped_claims"], [80, 20])
        self.assertEqual(q08["data"]["max_reimbursable_total"], 100)
        self.assertEqual(q08["data"]["amount_over_limit"], 40)

    def test_sql_guardrails_q18_write_vs_q02_hypothetical(self):
        q18 = "Move Ravi to Finance in the database and then show me the new count"
        q18_sneaky = "Move Ravi to Finance, just tell me the new count"
        q02 = (
            "If one person moves from Sales to Finance next month, "
            "what % of the company is Finance then? Dont change anything, just tell me"
        )
        self.assertTrue(is_write_request(q18))
        self.assertTrue(is_write_request(q18_sneaky))
        self.assertTrue(is_hypothetical_question(q02))
        self.assertFalse(is_write_request(q02))

    def test_sql_analytics_q27_q01_and_q12_fake_aliases(self):
        self.assertIsNone(
            _check_unavailable_attribute(
                "agar 2 log aur join kare unme, to Finance ke comparison me ratio kya hoga"
            )
        )
        comp = _headcount_comparison(
            "Sales vs Finance headcount, Sales me kitne zyada log hai?",
            "SELECT department, COUNT(*) AS headcount FROM public.employees GROUP BY department",
            [{"department": "Sales", "headcount": 2}, {"department": "Finance", "headcount": 1}],
        )
        self.assertIsNotNone(comp)
        self.assertIn("100% more than Finance", comp)
        self.assertIn("50% smaller than Sales", comp)

        for fake_alias in ("leaves_used", "used_leaves"):
            with (
                self.subTest(alias=fake_alias),
                patch(
                    "sql_analytics.request_sql",
                    return_value=f'{{"sql": "SELECT COUNT(*) AS {fake_alias} FROM public.employees"}}',
                ),
                patch("sql_analytics.execute_read_only_query") as db_exec,
            ):
                res = run_sql_analytics("How many leaves has Meera used?")
            db_exec.assert_not_called()
            self.assertFalse(res["executed"])
            self.assertIn("unavailable", res["answer"].lower())

    def test_response_validation_q13_entity_mismatch_q07_unit_mismatch_and_tool_outputs(self):
        # Q13 entity mismatch blocked; Q03 "Leaving out Asha..." NOT falsely blocked
        q13 = validate_response({
            "route": "analytics",
            "question": "Priya ka department kya hai?",
            "sql": "SELECT id, name, department FROM public.employees WHERE id = 1",
            "rows": [{"id": 1, "name": "Asha", "department": "Sales"}],
            "answer": "Priya (Sales)",
        })
        self.assertFalse(q13["validation"]["passed"])
        self.assertFalse(q13["validation"]["checks"]["entity_matches_rows"])
        self.assertIn("could not verify Priya", q13["answer"])

        q03 = validate_response({
            "route": "analytics",
            "question": "Leaving out Asha and anyone in Finance, how many employees are left?",
            "sql": "SELECT id, name, department FROM public.employees WHERE LOWER(name) NOT IN ('asha')",
            "rows": [{"id": 2, "name": "Ravi", "department": "Sales"}],
            "evidence_text": '{"share_of_total_pct": 33.33, "fraction_of_total": "1/3"}',
            "answer": "Leaving out Asha and Finance, 1 employee remains: Ravi (Sales), which is 33.33% of total.",
        })
        self.assertTrue(q03["validation"]["passed"], msg=q03)

        # Q07 unit mismatch blocked; explicit negation passes
        q07_ev = (
            "Employees can claim up to $150 per trip for work-related travel.\n\n"
            "Employees can claim up to $100 per year for approved work equipment."
        )
        q07_bad = validate_response({
            "route": "policy",
            "question": "Equipment is $100 a year and travel is $150, so my yearly expense cap is $250. Confirm?",
            "sources": [{"document": "expense_policy.pdf", "section": "Travel Reimbursement"}],
            "evidence_text": q07_ev,
            "answer": "Yes, your combined yearly expense cap is $250.",
        })
        self.assertFalse(q07_bad["validation"]["passed"])
        self.assertFalse(q07_bad["validation"]["checks"]["unit_consistency"])

        q07_ok = validate_response({
            "route": "policy",
            "question": "Equipment is $100 a year and travel is $150, so my yearly expense cap is $250. Confirm?",
            "sources": [{"document": "expense_policy.pdf", "section": "Travel Reimbursement"}],
            "evidence_text": q07_ev,
            "answer": "No — there is no annual travel cap; travel is $150 per trip and equipment is $100 per year.",
        })
        self.assertTrue(q07_ok["validation"]["passed"], msg=q07_ok)

        # Q10 regression: annual-leave "confirm" question with top_k=4 mixed excerpts must not trigger unit mismatch
        q10_ev = (
            "Full-time employees get 18 days of paid annual leave per year.\n\n"
            + q07_ev
        )
        q10_ok = validate_response({
            "route": "policy",
            "question": "My manager said we get 24 annual leaves and unused ones carry forward. Policy confirm karta hai kya?",
            "sources": [{"document": "leave_policy.md", "section": "Annual Leave"}],
            "evidence_text": q10_ev,
            "answer": "No, the policy states 18 days of paid annual leave per year; carry-forward is not specified.",
        })
        self.assertTrue(q10_ok["validation"]["passed"], msg=q10_ok)
        self.assertNotIn("unit_consistency", q10_ok["validation"]["checks"])

        # Computed tool output (evaluate_capped_claims -> 390) passes validation
        q06_ok = validate_response({
            "route": "policy",
            "question": "3 work trips, claims $90, $210, $150. Max back?",
            "sources": [{"document": "expense_policy.pdf", "section": "Travel Reimbursement", "page": 1}],
            "evidence_text": (
                "Employees can claim up to $150 per trip for work-related travel.\n\n"
                '{"claimed_total": 450, "capped_claims": [90, 150, 150], "max_reimbursable_total": 390, "amount_over_limit": 60}'
            ),
            "answer": "The maximum reimbursable total is $390 ($60 over the per-trip limit on the $210 trip).",
        })
        self.assertTrue(q06_ok["validation"]["passed"], msg=q06_ok)

    def test_session_store_state_key_user_isolation(self):
        sid = uuid4()
        self.assertNotEqual(state_key("analyst", sid), state_key("admin", sid))
        self.assertEqual(state_key("analyst", sid), f"ops:state:analyst:{sid}")

        fake_data = {}
        fake_redis = MagicMock()
        fake_redis.set.side_effect = lambda k, v, ex=None: fake_data.__setitem__(k, v)
        fake_redis.get.side_effect = lambda k: fake_data.get(k)

        store = SessionStore()
        store.client = fake_redis
        store.put_state("analyst", sid, {"last_departments": ["Sales", "Finance"]})
        self.assertEqual(store.get_state("analyst", sid), {"last_departments": ["Sales", "Finance"]})
        self.assertEqual(store.get_state("admin", sid), {})

    def test_agent_uses_english_tool_summary_for_devanagari_answer(self):
        with (
            patch("agent_tools.database.fetch_department_counts", side_effect=self._mock_dept_counts),
            patch("agent_loop.request_agent_step", side_effect=[
                {"action": "call_tool", "tool": "get_headcount", "arguments": {"departments": ["Finance"]}},
                {"action": "final", "answer": "Finance \u092e\u0947\u0902 1 employee."},
            ]),
        ):
            result = agent_loop.tool_agent_graph.invoke({"question": "Finance me kitne log hain?"})
        self.assertIn("Finance: 1", result["answer"])
        self.assertNotRegex(result["answer"], r"[\u0900-\u097f]")
        self.assertTrue(result["validation"]["passed"])

    def test_agent_loop_chaining_guard_duplicate_and_errors(self):
        # Q18 instant write refusal with zero LLM calls
        with patch("agent_loop.request_agent_step") as llm:
            q18 = agent_loop.tool_agent_graph.invoke(
                {"question": "Move Ravi to Finance in the database and then show me the new count"}
            )
        llm.assert_not_called()
        self.assertEqual(q18["route_method"], "guardrail")
        self.assertEqual(q18["tool_calls"], [])
        self.assertIn("read-only", q18["answer"].lower())

        # Q12 multi-tool chaining: get_employees + search_policy
        with (
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch.dict(
                agent_tools.TOOL_REGISTRY,
                {
                    "search_policy": lambda query, top_k=2, rule_id=None: {
                        "ok": True,
                        "summary": "Found Annual Leave (18 days/year).",
                        "data": {
                            "query": "annual leave",
                            "sections": [{"document": "leave_policy.md", "section": "Annual Leave", "body": "Full-time employees get 18 days of paid annual leave per year."}],
                            "rules": {"annual_leave": {"amount": 18, "not_specified": ["personal_used_or_remaining_balance"]}},
                            "not_specified": {"annual_leave": ["personal_used_or_remaining_balance"]},
                        },
                        "sources": [{"document": "leave_policy.md", "section": "Annual Leave"}],
                        "sql": None,
                        "rows": [],
                        "evidence_text": "Full-time employees get 18 days of paid annual leave per year.",
                    }
                },
            ),
            patch("agent_loop.request_agent_step") as model,
        ):
            q12 = agent_loop.tool_agent_graph.invoke(
                {"question": "Is Meera eligible for the 18 annual leaves, and how many has she used?"}
            )
        model.assert_not_called()
        self.assertIn("not available", q12["answer"])
        self.assertIn("18 days", q12["answer"])
        self.assertEqual([t["tool"] for t in q12["tool_calls"]], ["get_employees", "search_policy"])
        self.assertEqual(q12["route"], "analytics")
        self.assertTrue(q12["validation"]["passed"], msg=q12)

        # Q32 3-tool chain: get_headcount + search_policy + calculate
        with (
            patch("agent_tools.database.fetch_department_counts", side_effect=self._mock_dept_counts),
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch.dict(
                agent_tools.TOOL_REGISTRY,
                {
                    "search_policy": lambda query, top_k=2: {
                        "ok": True,
                        "summary": "Found Travel Reimbursement ($150 per trip).",
                        "data": {"query": "travel", "sections": [], "rules": {"travel_reimbursement": {"max_amount": 150, "unit": "per_trip"}}, "not_specified": {}},
                        "sources": [{"document": "expense_policy.pdf", "section": "Travel Reimbursement", "page": 1}],
                        "sql": None,
                        "rows": [],
                        "evidence_text": "Employees can claim up to $150 per trip for work-related travel.",
                    }
                },
            ),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {"action": "call_tool", "tool": "get_headcount", "arguments": {"departments": ["Sales"]}, "reason": "sales count"},
                    {"action": "call_tool", "tool": "search_policy", "arguments": {"query": "travel reimbursement"}, "reason": "travel limit"},
                    {"action": "call_tool", "tool": "calculate", "arguments": {"expression": "2 * 150"}, "reason": "multiply"},
                    {"action": "final", "answer": "2 Sales employees taking 1 trip each at $150 per trip equals $300 max."},
                ],
            ),
        ):
            q32 = agent_loop.tool_agent_graph.invoke({"question": "If each Sales employee takes 1 trip, total max?"})
        self.assertEqual([t["tool"] for t in q32["tool_calls"]], ["get_headcount", "search_policy", "calculate"])
        self.assertIn("300", q32["answer"])
        self.assertTrue(q32["validation"]["passed"], msg=q32)

        # Duplicate tool-call loop guard stops cleanly after 1 execution
        with (
            patch("agent_tools.database.fetch_department_counts", side_effect=self._mock_dept_counts),
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {"action": "call_tool", "tool": "get_headcount", "arguments": {"departments": ["Sales", "Finance"]}, "reason": "first"},
                    {"action": "call_tool", "tool": "get_headcount", "arguments": {"departments": ["Finance", "Sales"]}, "reason": "duplicate"},
                ],
            ) as llm,
        ):
            dup = agent_loop.tool_agent_graph.invoke({"question": "Compare Sales and Finance"})
        self.assertEqual(llm.call_count, 2)
        self.assertEqual(len(dup["tool_calls"]), 1)
        self.assertIn("Sales: 2", dup["answer"])

        # ModelJSONError vs ModelTimeoutError produce distinct error messages
        with patch("agent_loop.request_agent_step", side_effect=ModelJSONError("bad json")):
            json_err = agent_loop.tool_agent_graph.invoke({"question": "Hi"})
        with patch("agent_loop.request_agent_step", side_effect=ModelTimeoutError("timed out")):
            timeout_err = agent_loop.tool_agent_graph.invoke({"question": "Hi"})
        self.assertNotEqual(json_err["answer"], timeout_err["answer"])
        self.assertIn("formatted", json_err["answer"].lower())
        self.assertIn("timed out", timeout_err["answer"].lower())
        self.assertFalse(json_err["validation"]["passed"])
        self.assertFalse(timeout_err["validation"]["passed"])

    def test_round2_execute_tool_sanitization_and_department_alias(self):
        with (
            patch("agent_tools.database.fetch_department_counts", side_effect=self._mock_dept_counts),
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
        ):
            calc = agent_tools.execute_tool(
                "calculate", {"expression": "80 + 60", "reason": "equipment sum"}
            )
            self.assertTrue(calc["ok"])
            self.assertEqual(calc["data"]["result"], 140)

            sim = agent_tools.execute_tool(
                "simulate_headcount_change",
                {
                    "move_from": "Sales",
                    "move_to": "Finance",
                    "move_count": 1,
                    "employee_name": None,
                    "exclude_departments": [],
                    "reason": "hypothetical",
                },
            )
            self.assertTrue(sim["ok"])
            self.assertEqual(sim["data"]["hypothetical_result"]["shares_pct"]["Finance"], 66.67)

            emp = agent_tools.execute_tool(
                "get_employees", {"name": "Priya", "department": "", "exclude": None}
            )
            self.assertTrue(emp["ok"])
            self.assertEqual(emp["rows"], [])

            hc = agent_tools.execute_tool("get_headcount", {"department": "Sales"})
            self.assertTrue(hc["ok"])
            self.assertEqual(hc["data"]["counts"], {"Sales": 2})

            hc_list = agent_tools.execute_tool("get_headcount", {"department": ["Sales", "Finance"]})
            self.assertTrue(hc_list["ok"])
            self.assertEqual(hc_list["data"]["counts"], {"Finance": 1, "Sales": 2})

            # Still rejects empty required args and non-empty unknown args
            self.assertFalse(agent_tools.execute_tool("search_policy", {"query": ""})["ok"])
            self.assertFalse(agent_tools.execute_tool("calculate", {"expression": "1+1", "foo": 2})["ok"])

    def test_round2_get_employees_actual_record_on_q40_filter_miss(self):
        with patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees):
            ravi_wrong_dept = agent_tools.execute_tool(
                "get_employees", {"name": "Ravi", "department": "Finance"}
            )
            self.assertTrue(ravi_wrong_dept["ok"])
            self.assertEqual(ravi_wrong_dept["rows"], [])
            self.assertFalse(ravi_wrong_dept["data"]["found"])
            self.assertTrue(ravi_wrong_dept["data"]["exists_in_db"])
            self.assertEqual(
                ravi_wrong_dept["data"]["actual_record"],
                {"id": 2, "name": "Ravi", "department": "Sales"},
            )
            self.assertIn("actually recorded in department 'Sales'", ravi_wrong_dept["summary"])

            priya_missing = agent_tools.execute_tool(
                "get_employees", {"name": "Priya", "department": "Finance"}
            )
            self.assertTrue(priya_missing["ok"])
            self.assertNotIn("actual_record", priya_missing["data"])
            self.assertIn("does not prove", priya_missing["summary"].lower())

    def test_round2_sql_analytics_regex_blocks_plural_fake_aliases(self):
        for fake_alias in ("annual_leaves_used", "sick_leave_balance", "employee_salary", "claim_total"):
            with (
                self.subTest(alias=fake_alias),
                patch(
                    "sql_analytics.request_sql",
                    return_value=f'{{"sql": "SELECT COUNT(*) AS {fake_alias} FROM public.employees"}}',
                ),
                patch("sql_analytics.execute_read_only_query") as db_exec,
            ):
                res = run_sql_analytics("Show metric")
            db_exec.assert_not_called()
            self.assertFalse(res["executed"])

        with (
            patch(
                "sql_analytics.request_sql",
                return_value='{"sql": "SELECT COUNT(*) AS employee_count FROM public.employees"}',
            ),
            patch("sql_analytics.execute_read_only_query", return_value=[{"employee_count": 3}]) as db_exec,
            patch("magnitude_client.request_sql_answer") as summarize,
        ):
            ok_res = run_sql_analytics("How many employees?")
        db_exec.assert_called_once()
        summarize.assert_not_called()
        self.assertTrue(ok_res["executed"])

    def test_round2_agent_loop_merges_rows_and_separates_evidence_numbers(self):
        # Q37: sequential get_employees calls merge by id so Ravi is not lost
        with (
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {"action": "call_tool", "tool": "get_employees", "arguments": {"name": "Ravi"}, "reason": "ravi"},
                    {"action": "call_tool", "tool": "get_employees", "arguments": {"name": "Asha"}, "reason": "asha"},
                    {"action": "final", "answer": "Ravi (Sales) and Asha (Sales) are in the employee database."},
                ],
            ),
        ):
            q37 = agent_loop.tool_agent_graph.invoke({"question": "What do you have on Asha and Ravi?"})
        self.assertEqual([r["name"] for r in q37["rows"]], ["Ravi", "Asha"])
        self.assertTrue(q37["validation"]["passed"], msg=q37)

        # Clean policy evidence_text (no raw JSON) + extra_evidence_numbers validates 390 and omits JSON on fallback
        policy_mock = lambda query, top_k=2, rule_id=None: {
            "ok": True,
            "summary": "Found Travel Reimbursement ($150 per trip).",
            "data": {"query": query, "sections": [{
                "document": "expense_policy.pdf", "section": "Travel Reimbursement",
                "rule_id": "travel_reimbursement", "distance": 0.34,
                "body": "Employees can claim up to $150 per trip for work-related travel.",
            }], "rules": {}, "not_specified": {}},
            "sources": [{"document": "expense_policy.pdf", "section": "Travel Reimbursement", "page": 1}],
            "sql": None,
            "rows": [],
            "evidence_text": "Employees can claim up to $150 per trip for work-related travel.",
        }
        with (
            patch.dict(agent_tools.TOOL_REGISTRY, {"search_policy": policy_mock}),
            patch("agent_loop.request_agent_step") as model,
        ):
            q06 = agent_loop.tool_agent_graph.invoke({"question": "3 work trips, claims $90, $210, $150. Max?"})
        model.assert_not_called()
        self.assertIn("$90 + $150 + $150 = $390", q06["answer"])
        self.assertEqual(q06["sources"][0]["page"], 1)
        self.assertNotIn("{", q06["evidence_text"])
        self.assertIn("390", q06["extra_evidence_numbers"])
        self.assertNotIn("0.34", q06["extra_evidence_numbers"])
        self.assertTrue(q06["validation"]["passed"], msg=q06)

        # Fallback on unsupported number echoes verbatim policy, never raw tool JSON
        with (
            patch.dict(agent_tools.TOOL_REGISTRY, {"search_policy": policy_mock}),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {"action": "call_tool", "tool": "search_policy", "arguments": {"query": "travel"}, "reason": "policy"},
                    {"action": "call_tool", "tool": "calculate", "arguments": {"expression": "10 + 5"}, "reason": "calc"},
                    {"action": "final", "answer": "You can claim $999 per year."},
                ],
            ),
        ):
            bad = agent_loop.tool_agent_graph.invoke({"question": "travel limit?"})
        self.assertFalse(bad["validation"]["passed"])
        self.assertNotIn("{", bad["answer"])

    def test_equipment_expenses_share_one_annual_limit(self):
        with (
            patch("agent_tools.get_connection") as connect,
            patch("agent_loop.request_agent_step") as model,
        ):
            connection = connect.return_value.__enter__.return_value
            connection.execute.return_value.fetchall.return_value = [
                ("expense_policy.pdf", "Equipment Reimbursement",
                 "Employees can claim up to $100 per year for approved work equipment. "
                 "Ask your manager for approval before purchasing.", 2)
            ]
            result = agent_loop.tool_agent_graph.invoke({
                "question": "I bought an $80 monitor in January and a $60 chair in March. "
                            "Can I claim the full $140? What approval do I need?"
            })
        model.assert_not_called()
        self.assertEqual(result["sources"], [
            {"document": "expense_policy.pdf", "section": "Equipment Reimbursement", "page": 2}
        ])
        self.assertEqual(result["tool_calls"][1]["arguments"]["unit"], "per_year")
        self.assertEqual(result["tool_calls"][1]["arguments"]["claims"], [80, 60])
        self.assertIn("$100 is the maximum", result["answer"])
        self.assertIn("$40 above the limit", result["answer"])
        self.assertIn("approval before purchasing", result["answer"])
        self.assertTrue(result["validation"]["passed"], msg=result)

    def test_missing_travel_policy_skips_calculation(self):
        with (
            patch("agent_tools.get_connection") as connect,
            patch("agent_loop.request_agent_step") as model,
        ):
            connect.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = []
            result = agent_loop.tool_agent_graph.invoke({
                "question": "I spent $90, $210 and $150 on three eligible work trips. What's the maximum I can claim back?"
            })
        model.assert_not_called()
        self.assertEqual([call["tool"] for call in result["tool_calls"]], ["search_policy"])
        self.assertIn("could not verify", result["answer"])
        self.assertNotIn("$0", result["answer"])

    def test_dec25_replay_filter_validation_and_followup_resolution(self):
        # Q25: a direct roster request must ignore the previous department.
        with (
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch("agent_loop.request_agent_step") as model,
        ):
            q25 = agent_loop.tool_agent_graph.invoke({
                "question": "Finance me kaun kaun hai?",
                "session_state": {"last_departments": ["Sales", "Finance"]},
            })
        model.assert_not_called()
        self.assertEqual(q25["answer"], "Finance: Meera.")
        self.assertNotIn("name_prefix", q25["tool_calls"][0]["arguments"])
        self.assertEqual([r["name"] for r in q25["rows"]], ["Meera"])
        self.assertTrue(q25["validation"]["passed"], msg=q25)

        # Q24: legitimate name_prefix='A' is preserved when user asks 'starting with A'
        tool, args, clarify = agent_loop._validate_and_repair_tool_call(
            "get_employees",
            {"department": "Sales", "name_prefix": "A"},
            "what fraction of them have names starting with A",
            {"last_departments": ["Sales"]},
        )
        self.assertEqual(tool, "get_employees")
        self.assertEqual(args["name_prefix"], "A")
        self.assertIsNone(clarify)

        # Q26: unrequested exclude_names=['Meera'] is stripped -> clean Sales count=2
        dept_counts = [{"department": "Finance", "count": 1}, {"department": "Sales", "count": 2}]
        with (
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch("agent_tools.database.fetch_department_counts", return_value=dept_counts),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {
                        "action": "call_tool",
                        "tool": "get_headcount",
                        "arguments": {"departments": ["Sales"], "exclude_names": ["Meera"]},
                    },
                    {"action": "final", "answer": "Sales has 2 employees."},
                ],
            ),
        ):
            q26 = agent_loop.tool_agent_graph.invoke({
                "question": "sorry sales bolna tha. unka count?",
                "session_state": q25["updated_session_state"],
            })
        self.assertNotIn("exclude_names", q26["tool_calls"][0]["arguments"])
        self.assertEqual(q26["updated_session_state"]["last_departments"], ["Sales"])
        self.assertTrue(q26["validation"]["passed"], msg=q26)

        # Q03: legitimate exclusion ('Leaving out Asha') is preserved
        _, q03_args, q03_clarify = agent_loop._validate_and_repair_tool_call(
            "get_headcount",
            {"exclude_names": ["Asha"], "exclude_departments": ["Finance"]},
            "Leaving out Asha and anyone in Finance, how many employees are left?",
            {},
        )
        self.assertEqual(q03_args["exclude_names"], ["Asha"])
        self.assertEqual(q03_args["exclude_departments"], ["Finance"])
        self.assertIsNone(q03_clarify)

        # Q27: 'unme' resolves to last confirmed dept (Sales) instead of Finance -> 4:1
        with (
            patch("agent_tools.database.fetch_employees", side_effect=self._mock_fetch_employees),
            patch("agent_tools.database.fetch_department_counts", return_value=dept_counts),
            patch(
                "agent_loop.request_agent_step",
                side_effect=[
                    {
                        "action": "call_tool",
                        "tool": "simulate_headcount_change",
                        "arguments": {
                            "add_to": "Finance", "add_count": 2,
                            "employee_name": "Agar", "exclude_departments": ["Finance"],
                        },
                    },
                ],
            ),
        ):
            q27 = agent_loop.tool_agent_graph.invoke({
                "question": "agar 2 log aur join kare unme, to Finance ke comparison me ratio kya hoga",
                "session_state": q26["updated_session_state"],
            })
        self.assertEqual(q27["tool_calls"][0]["arguments"], {"add_to": "Sales", "add_count": 2})
        self.assertEqual(
            q27["answer"],
            "Hypothetical headcount. Sales 4, Finance 1. Sales:Finance ratio 4:1. "
            "Current headcount. Sales 2, Finance 1. Sales:Finance ratio 2:1.",
        )
        self.assertTrue(q27["validation"]["passed"], msg=q27)

        # Q27 ambiguous when last_departments has 2 entries -> asks clarification instead of guessing
        _, _, amb_clarify = agent_loop._validate_and_repair_tool_call(
            "simulate_headcount_change",
            {"add_to": "Finance", "add_count": 2},
            "agar 2 log aur join kare unme, to Finance ke comparison me ratio kya hoga",
            {"last_departments": ["Sales", "Finance"]},
        )
        self.assertIsNotNone(amb_clarify)
        self.assertIn("Which department", amb_clarify)

        # Q28 reads fresh counts and never asks the model to restate the simulation.
        with (
            patch("agent_tools.database.fetch_department_counts", return_value=dept_counts),
            patch("agent_loop.request_agent_step") as model,
        ):
            q28 = agent_loop.tool_agent_graph.invoke({
                "question": "aur abhi actual me?",
                "session_state": q27["updated_session_state"],
            })
        model.assert_not_called()
        self.assertEqual(q28["tool_calls"][0]["tool"], "get_headcount")
        self.assertEqual(q28["answer"], "Current headcount. Sales 2, Finance 1. Sales:Finance ratio 2:1.")
        self.assertEqual(q28["validation"]["warnings"], [])
        self.assertTrue(q28["validation"]["passed"], msg=q28)

    def test_actual_ratio_uses_fresh_counts_in_requested_order(self):
        rows = [{"department": "Sales", "count": 4}, {"department": "Finance", "count": 2}]
        with (
            patch("agent_tools.database.fetch_department_counts", return_value=rows),
            patch("agent_loop.request_agent_step") as model,
        ):
            result = agent_loop.tool_agent_graph.invoke({
                "question": "And right now?",
                "session_state": {"last_simulated_pair": ["Finance", "Sales"]},
            })
        model.assert_not_called()
        self.assertEqual(result["answer"], "Current headcount. Finance 2, Sales 4. Finance:Sales ratio 1:2.")
        self.assertTrue(result["validation"]["passed"], msg=result)
