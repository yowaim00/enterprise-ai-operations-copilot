import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx2

from interpret_question import main


class QuestionInterpreterTest(unittest.TestCase):
    def test_valid_reply_uses_department_for_count(self):
        output = io.StringIO()
        with (
            patch("builtins.input", return_value="sales employee kitne?"),
            patch("interpret_question.request_reply", return_value='{"department": "Sales"}') as model,
            patch("interpret_question.count_employees", return_value=2) as count,
            redirect_stdout(output),
        ):
            main()

        model.assert_called_once_with("sales employee kitne?")
        count.assert_called_once_with("Sales")
        self.assertEqual(output.getvalue().strip(), "Sales headcount: 2")

    def test_unusable_replies_skip_database(self):
        for reply in ('{"department": "Unsupported"}', "Department is Sales", "{}", "[]"):
            with self.subTest(reply=reply):
                output = io.StringIO()
                with (
                    patch("builtins.input", return_value="Leave policy kya hai?"),
                    patch("interpret_question.request_reply", return_value=reply),
                    patch("interpret_question.count_employees") as count,
                    redirect_stdout(output),
                ):
                    main()

                count.assert_not_called()
                self.assertEqual(output.getvalue().strip(), "Please choose Sales or Finance.")

    def test_model_connection_failure_skips_database(self):
        output = io.StringIO()
        with (
            patch("builtins.input", return_value="sales employee kitne?"),
            patch("magnitude_client.httpx2.post", side_effect=httpx2.ConnectError("offline")),
            patch("interpret_question.count_employees") as count,
            redirect_stdout(output),
        ):
            main()

        count.assert_not_called()
        self.assertIn("Model se reply nahi mila.", output.getvalue())
