import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from main import app


class HeadcountTest(unittest.TestCase):
    def test_sales_headcount(self):
        with patch("main.count_employees", return_value=2) as count_employees:
            response = TestClient(app).get("/headcount?department=Sales")

        count_employees.assert_called_once_with("Sales")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"department": "Sales", "count": 2})
