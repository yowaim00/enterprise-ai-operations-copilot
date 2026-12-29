import os
import unittest
from unittest.mock import MagicMock, patch

import agent_loop
import agent_tools
import policy_store
from response_validation import validate_response


class AnswerQualityTest(unittest.TestCase):
    def scripted_chat(self, question, answer, tool=None, **arguments):
        decisions = []
        if tool:
            decisions.append({"action": "call_tool", "tool": tool, "arguments": arguments})
        decisions.append({"action": "final", "answer": answer})
        with (
            patch("agent_loop.request_agent_step", side_effect=decisions),
            patch("agent_tools.database.fetch_employees", return_value=[
                {"id": 9, "name": "Nina", "department": "Finance"},
            ]),
            patch("agent_tools.database.fetch_department_counts", return_value=[
                {"department": "Finance", "count": 1}, {"department": "Sales", "count": 2},
            ]),
        ):
            return agent_loop.tool_agent_graph.invoke({"question": question})

    def test_salary_refusal_survives_employee_lookup(self):
        checked = validate_response({
            "question": "What is the employee's salary?", "route": "analytics",
            "sql": "SELECT name, department FROM public.employees",
            "rows": [{"name": "Nina", "department": "Finance"}],
            "answer": "Salary is not available.",
        })
        self.assertEqual(checked["answer"], "Salary is not available.")
        self.assertTrue(checked["validation"]["passed"])
        result = self.scripted_chat(
            "How much does Nina earn?", "Salary is not available.",
            "get_employees", name="Nina",
        )
        self.assertIn("salary", result["answer"].lower())
        self.assertIn("not available", result["answer"].lower())
        self.assertNotIn("{", result["answer"])

    def test_roster_with_unverified_number_has_readable_fallback(self):
        result = self.scripted_chat(
            "Who works in Finance?", "Nina works in Finance. There are 87 employees.",
            "get_employees", department="Finance",
        )
        self.assertIn("Nina", result["answer"])
        self.assertNotIn("87", result["answer"])
        self.assertNotIn("{", result["answer"])

    def test_raw_model_output_is_never_displayed(self):
        for answer in ['{"answer": "Hi"}', 'Results: [{"count": 1}]', "[1, 2, 3]"]:
            with self.subTest(answer=answer):
                result = self.scripted_chat("Hello", answer)
                self.assertNotRegex(result["answer"], r"[{}\[\]]")

    def test_company_claim_without_tool_is_rejected(self):
        for question, answer in [
            ("Nina ki salary kitni hai?", "Nina's salary is $5,000."),
            ("Can I roll over unused leave?", "You can carry forward 5 days."),
            ("Who works in Finance?", "Nina works in Finance."),
        ]:
            with self.subTest(question=question):
                result = self.scripted_chat(question, answer)
                self.assertNotEqual(result["answer"], answer)
                self.assertNotRegex(result["answer"], r"5,000|5 days|Nina works")

    def test_wrong_department_count_and_employee_are_rejected(self):
        for question, wrong, tool in [
            ("Compare headcounts across departments.", "Finance has 2 employees.", "get_headcount"),
            ("Who works in Finance?", "Asha works in Finance.", "get_employees"),
        ]:
            with self.subTest(question=question):
                args = {"departments": ["Finance", "Sales"]} if tool == "get_headcount" else {"department": "Finance"}
                result = self.scripted_chat(question, wrong, tool, **args)
                self.assertNotEqual(result["answer"], wrong)
                self.assertIn("Finance", result["answer"])
                self.assertIn("1" if tool == "get_headcount" else "Nina", result["answer"])

    def test_validator_checks_department_bindings(self):
        for rows, answer in [
            ([{"department": "Finance", "count": 1}, {"department": "Sales", "count": 2}],
             "Finance has 2 employees."),
            ([{"name": "Nina", "department": "Finance"}], "Asha works in Finance."),
        ]:
            with self.subTest(answer=answer):
                result = validate_response({
                    "route": "analytics", "sql": "SELECT * FROM public.employees",
                    "rows": rows, "answer": answer,
                })
                self.assertFalse(result["validation"]["passed"])

    def test_employee_answers_ignore_model_rewording(self):
        for question in ("Who is on the Finance team?", "Finance mein kaun kaam karta hai?"):
            with self.subTest(question=question):
                result = self.scripted_chat(question, "No employees are available.", "get_employees", department="Finance")
                self.assertIn("Nina", result["answer"])
                self.assertNotIn("No employees", result["answer"])

    def test_missing_data_is_handled_before_model(self):
        for question in (
            "What does an employee earn each month?", "Kitni salary milti hai?",
            "Who is my supervisor?", "Mera manager kaun hai?",
            "When did the employee start?", "Employee kab join hua?",
            "How much PTO do I have left?", "Meri kitni chutti bachi hai?",
            "Can I carry unused leave over?", "Leave carry forward kar sakta hu?",
        ):
            with self.subTest(question=question), patch("agent_loop.request_agent_step") as model:
                result = agent_loop.tool_agent_graph.invoke({"question": question})
                model.assert_not_called()
                self.assertIn("not available", result["answer"])

    def test_policy_questions_still_reach_the_model(self):
        for question in (
            "How many annual leave days do we get?", "Sick leave kitni milti hai?",
            "Do I need manager approval for equipment reimbursement?",
        ):
            with self.subTest(question=question), patch(
                "agent_loop.request_agent_step", return_value={"action": "final", "answer": "Please clarify."}
            ) as model:
                agent_loop.tool_agent_graph.invoke({"question": question})
                model.assert_called_once()

    def test_unsupported_claims_do_not_need_a_company_question(self):
        for claim in ("Nina's salary is $5,000.", "You can carry forward 5 days.", "Finance has 2 employees."):
            with self.subTest(claim=claim):
                result = self.scripted_chat("Hi", claim)
                self.assertFalse(result["validation"]["passed"])
                self.assertNotIn(claim, result["answer"])

    def test_general_chat_can_answer_without_tools(self):
        for question, answer in [
            ("Good morning!", "Good morning!"),
            ("Explain the difference between AI and automation.", "AI can learn patterns. Automation runs a workflow."),
            ("What is headcount?", "Headcount is the number of employees in a group."),
            ("What can you help me with?", "I can look up policies and employee records."),
            ("How could AI help Finance employees?", "AI could help staff review documents."),
        ]:
            with self.subTest(question=question):
                result = self.scripted_chat(question, answer)
                self.assertEqual(result["answer"], answer)
                self.assertTrue(result["validation"]["passed"])

    def test_department_order_and_ambiguous_requests(self):
        with (
            patch("agent_loop.request_agent_step") as model,
            patch("agent_tools.database.fetch_department_counts", return_value=[
                {"department": "Finance", "count": 1}, {"department": "Sales", "count": 2},
            ]),
            patch("agent_tools.database.fetch_employees", side_effect=lambda department=None, **kwargs: [
                {"id": i, "name": name, "department": dept}
                for i, name, dept in [(1, "Sam", "Sales"), (2, "Lee", "Sales"), (3, "Nina", "Finance")]
                if not department or dept == department
            ]),
        ):
            first = agent_loop.tool_agent_graph.invoke({"question": "Sales mein kaun hai?"})
            second = agent_loop.tool_agent_graph.invoke({
                "question": "Finance mein kaun hai?", "session_state": first["updated_session_state"],
            })
            difference = agent_loop.tool_agent_graph.invoke({
                "question": "How many more people are in the first team?",
                "session_state": second["updated_session_state"],
            })
            share = agent_loop.tool_agent_graph.invoke({
                "question": "What is the first department's share?",
                "session_state": difference["updated_session_state"],
            })
            self.assertIn("Sales has 1 more employee than Finance", difference["answer"])
            self.assertIn("66.67%", share["answer"])
            for q in ("Us department mein kitne log hain?", "How much reimbursement can I get?", "How many holidays do I have?"):
                result = agent_loop.tool_agent_graph.invoke({"question": q})
                self.assertIn("?", result["answer"])
            model.assert_not_called()

    def test_unavailable_fields_can_include_verified_context(self):
        with (
            patch("agent_loop.request_agent_step") as model,
            patch("agent_tools.database.fetch_employees", return_value=[
                {"id": 11, "name": "Kim", "department": "Support"},
            ]),
            patch("agent_tools.get_connection") as connect,
        ):
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchall.return_value = [
                ("leave_policy.md", "Sick Leave", "Employees get 12 paid sick days a year.", 0)
            ]
            result = agent_loop.tool_agent_graph.invoke({"question": "How many sick leave days has Kim used?"})
            self.assertIn("not available", result["answer"])
            self.assertIn("12 paid sick days", result["answer"])
            self.assertEqual(result["route"], "analytics")
            self.assertTrue(result["validation"]["passed"])
            manager = agent_loop.tool_agent_graph.invoke({"question": "Who manages Kim and Dana?"})
            self.assertIn("Kim works in Support", manager["answer"])
            self.assertIn("Dana is not present", manager["answer"])
            self.assertIn("not available", manager["answer"])
            model.assert_not_called()

    def test_single_policy_uses_cited_text_instead_of_model_guess(self):
        with (
            patch("agent_loop.request_agent_step", return_value={
                "action": "call_tool", "tool": "search_policy", "arguments": {"query": "leave"},
            }),
            patch("agent_tools.get_connection") as connect,
        ):
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchall.return_value = [
                ("leave_policy.md", "Sick Leave", "Employees get 12 paid sick days a year.", 0)
            ]
            result = agent_loop.tool_agent_graph.invoke({"question": "Bimar hone par kitni chutti milegi?"})
            self.assertEqual(result["answer"], "Employees get 12 paid sick days a year.")
            self.assertEqual(result["sources"][0]["section"], "Sick Leave")
            self.assertTrue(result["validation"]["passed"])

    def test_equipment_spelling_does_not_trigger_ambiguous_reimbursement(self):
        for question in ("Equipmnt reimbursmnt kitna hai?", "How much equipment reimbursement can I get?"):
            with self.subTest(question=question):
                self.assertFalse(agent_loop.guard_node({"question": question})["blocked"])
                self.assertEqual(agent_loop._single_policy_topic(question), "equipment_reimbursement")

    def test_distant_policy_sections_are_excluded(self):
        connection = MagicMock()
        connection.execute.return_value.fetchall.return_value = [
            ("leave.md", "Sick Leave", "Sick leave.", 0, 0.92),
            ("expense.pdf", "Travel", "Travel costs.", 1, 0.97),
        ]
        with patch("embeddings.embed_query", return_value=[0.1]):
            self.assertEqual(policy_store.retrieve_semantic_sections("How do stars form?", connection), [])
            with patch("agent_tools.get_connection") as connect:
                connect.return_value.__enter__.return_value = connection
                result = agent_tools.search_policy("How do stars form?", top_k=4)
        self.assertEqual(result["sources"], [])

    def test_policy_cutoff_is_configurable_for_all_result_sizes(self):
        connection = MagicMock()
        connection.execute.return_value.fetchall.return_value = [
            ("leave.md", "Sick Leave", "Sick leave.", 0, 0.30),
            ("expense.pdf", "Travel", "Travel costs.", 1, 0.31),
        ]
        with patch("embeddings.embed_query", return_value=[0.1]):
            for top_k in (1, 2, 4):
                with self.subTest(top_k=top_k), patch.dict(os.environ, {"POLICY_DISTANCE_THRESHOLD": "0.30"}):
                    result = policy_store.retrieve_semantic_sections("Sick leave", connection, top_k)
                    self.assertEqual([row[1] for row in result], ["Sick Leave"])
            with patch.dict(os.environ, {"POLICY_DISTANCE_THRESHOLD": "nan"}):
                with self.assertRaises(ValueError):
                    policy_store.retrieve_semantic_sections("Sick leave", connection)

    def test_nearby_but_uncovered_policy_topics_are_excluded(self):
        connection = MagicMock()
        for question in ("Is there a parking policy?", "Can I take leave for my sick parent?", "Remote work policy?"):
            with self.subTest(question=question):
                self.assertEqual(policy_store.retrieve_semantic_sections(question, connection), [])
        connection.execute.assert_not_called()
