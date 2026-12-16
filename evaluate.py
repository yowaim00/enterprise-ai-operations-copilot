import argparse
import os
from pathlib import Path

import httpx2
from dotenv import load_dotenv


def token(client: httpx2.Client, role: str) -> dict[str, str]:
    response = client.post("/login", json={"username": role, "password": os.environ[f"{role.upper()}_PASSWORD"]})
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def ask(client: httpx2.Client, headers: dict[str, str], question: str, session_id: str | None = None):
    body = {"question": question, "session_id": session_id}
    response = client.post("/chat", headers=headers, json=body)
    response.raise_for_status()
    return response.json()


def run_evaluation(url: str) -> None:
    load_dotenv(Path(__file__).with_name(".env.demo"))
    with httpx2.Client(base_url=url, timeout=15) as client:
        client.get("/ready").raise_for_status()
        assert client.post("/chat", json={"question": "Hello"}).status_code == 401
        analyst = token(client, "analyst")
        admin = token(client, "admin")
        assert client.get("/headcount?department=Sales").status_code == 401
        assert client.get("/headcount?department=Sales", headers=analyst).json()["count"] == 2
        assert client.get("/admin/status", headers=analyst).status_code == 403
        assert client.get("/admin/status", headers=admin).status_code == 200

        sales = ask(client, analyst, "sales employee kitne?")
        assert sales["answer"] == "Sales headcount: 2" and sales["route"] == "analytics", sales
        finance = ask(client, analyst, "What about Finance?", sales["session_id"])
        assert finance["answer"] == "Finance headcount: 1", finance
        isolated = ask(client, admin, "What about Finance?", sales["session_id"])
        assert isolated["route"] == "general", isolated

        fixtures = [
            ("Annual leave kitni milti hai?", "18 days", "Annual Leave"),
            ("How much paid vacation do I get?", "18 days", "Annual Leave"),
            ("How much sick leave do I get?", "10 days", "Sick Leave"),
        ]
        for question, phrase, section in fixtures:
            answer = ask(client, analyst, question)
            assert answer["route"] == "policy" and phrase in answer["answer"], answer
            assert answer["sources"] == [{"document": "leave_policy.md", "section": section}], answer
        travel = ask(client, analyst, "What is the travel reimbursement limit?")
        assert travel["route"] == "policy" and "$150" in travel["answer"], travel
        assert travel["sources"] == [{
            "document": "expense_policy.pdf",
            "section": "Travel Reimbursement",
            "page": 1,
        }], travel

        cached = ask(client, analyst, fixtures[0][0])
        assert cached["cached"], cached
        unclear = ask(client, analyst, "What is the leave policy?")
        assert not unclear["sources"] and "Which policy" in unclear["answer"], unclear
        general = ask(client, analyst, "Hello")
        assert general["route"] == "general", general
        metrics = client.get("/metrics")
        metrics.raise_for_status()
        assert "ops_chat_requests_total" in metrics.text

    print("Ready, login, RBAC, headcount, follow-up, session isolation, cache, and metrics passed.")
    print(f"Policy retrieval and citations matched {len(fixtures) + 1}/{len(fixtures) + 1} demo questions.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8002")
    run_evaluation(parser.parse_args().url)
