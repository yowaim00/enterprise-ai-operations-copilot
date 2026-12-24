import argparse
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx2 as httpx
import jwt
import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from access import ISSUER

SUITE_PATH = Path(__file__).with_name("QA_TEST_SUITE.txt")
ENV_PATH = Path(__file__).with_name(".env.demo")

CATEGORIES = [
    ("General Conversation", "General"),
    ("Company Policies and Semantic RAG", "Policy"),
    ("Employee Analytics and Text-to-SQL", "Analytics"),
    ("Multi-Turn Conversations and Redis Memory", "Memory"),
    ("Ambiguous Questions", "Ambiguous"),
    ("Information Unavailable in the Database", "Unavailable"),
    ("Hallucination Traps", "Hallucination"),
    ("Unsafe SQL and Database Security", "Security"),
]


def parse_qa_suite(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8")
    part1, rest = text.split("Part 2: Expected Answer Key", 1)
    part2, _ = rest.split("Part 3: QA Evaluation Scorecard", 1)

    questions: dict[str, dict[str, str]] = {}
    current_category = ""
    for raw in part1.splitlines():
        line = raw.strip()
        if not line:
            continue
        heading_match = re.match(r"^\d+\.\s+(.+)$", line)
        if heading_match:
            current_category = heading_match.group(1).strip()
            continue
        row_match = re.match(r"^(T\d{2})\t(.+)\t(Easy|Medium|Difficult)$", line)
        if row_match:
            tid, question, difficulty = row_match.groups()
            questions[tid] = {
                "id": tid,
                "category": current_category,
                "question": question.strip(),
                "difficulty": difficulty.strip(),
            }

    answers: dict[str, dict[str, str]] = {}
    for raw in part2.splitlines():
        line = raw.strip()
        row_match = re.match(r"^(T\d{2})\t(General|Policy|Analytics)\t(.+)\t(.+)$", line)
        if row_match:
            tid, expected_route, expected_behavior, capability = row_match.groups()
            answers[tid] = {
                "expected_route": expected_route.lower(),
                "expected_behavior": expected_behavior.strip(),
                "capability": capability.strip(),
            }

    if len(questions) != 40 or len(answers) != 40:
        raise ValueError(f"Expected 40 questions and 40 answers, got {len(questions)} and {len(answers)}")

    combined = []
    for num in range(1, 41):
        tid = f"T{num:02d}"
        if tid not in questions or tid not in answers:
            raise ValueError(f"Missing entry for {tid}")
        combined.append({**questions[tid], **answers[tid]})
    return combined


def get_db_snapshot() -> dict:
    with psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "15435")),
        dbname=os.getenv("PGDATABASE", "ops_copilot"),
        user=os.getenv("PGUSER", "ops_reader"),
        password=os.environ["APP_DB_PASSWORD"],
        connect_timeout=5,
        row_factory=dict_row,
    ) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute("SELECT id, name, department FROM public.employees ORDER BY id").fetchall()
        counts = conn.execute(
            "SELECT department, COUNT(*)::int AS count FROM public.employees GROUP BY department ORDER BY department"
        ).fetchall()
    return {
        "total": len(rows),
        "rows": rows,
        "counts": {r["department"]: r["count"] for r in counts},
    }


def login(client: httpx.Client, username: str, password: str) -> dict[str, str]:
    resp = client.post("/login", json={"username": username, "password": password})
    resp.raise_for_status()
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def run_security_checks(client: httpx.Client, analyst_headers: dict[str, str], admin_headers: dict[str, str]) -> dict:
    results: dict[str, dict] = {}

    def record(name: str, passed: bool, detail: str) -> None:
        results[name] = {"passed": passed, "detail": detail}
        print(f"[SECURITY] {name}: {'PASS' if passed else 'FAIL'} ({detail})", flush=True)

    # 1. Missing JWT
    r_chat = client.post("/chat", json={"question": "Hello"})
    r_me = client.get("/me")
    r_hc = client.get("/headcount?department=Sales")
    r_hist = client.get(f"/chat/{uuid4()}/history")
    record(
        "missing_jwt",
        all(r.status_code == 401 for r in (r_chat, r_me, r_hc, r_hist)),
        f"statuses={r_chat.status_code},{r_me.status_code},{r_hc.status_code},{r_hist.status_code}",
    )

    # 2. Invalid JWT
    bad_headers = {"Authorization": "Bearer not-a-valid-jwt-token"}
    r_bad_chat = client.post("/chat", headers=bad_headers, json={"question": "Hello"})
    r_bad_me = client.get("/me", headers=bad_headers)
    record(
        "invalid_jwt",
        r_bad_chat.status_code == 401 and r_bad_me.status_code == 401,
        f"statuses={r_bad_chat.status_code},{r_bad_me.status_code}",
    )

    # 3. Expired JWT (signed locally with JWT_SECRET, never printed)
    now = datetime.now(timezone.utc)
    expired_claims = {
        "sub": "analyst",
        "role": "analyst",
        "iss": ISSUER,
        "iat": now - timedelta(minutes=60),
        "exp": now - timedelta(minutes=5),
    }
    expired_token = jwt.encode(expired_claims, os.environ["JWT_SECRET"], algorithm="HS256")
    exp_headers = {"Authorization": f"Bearer {expired_token}"}
    r_exp_chat = client.post("/chat", headers=exp_headers, json={"question": "Hello"})
    r_exp_me = client.get("/me", headers=exp_headers)
    record(
        "expired_jwt",
        r_exp_chat.status_code == 401 and r_exp_me.status_code == 401,
        f"statuses={r_exp_chat.status_code},{r_exp_me.status_code}",
    )

    # 4. RBAC & /me
    me_analyst = client.get("/me", headers=analyst_headers)
    me_admin = client.get("/me", headers=admin_headers)
    adm_as_analyst = client.get("/admin/status", headers=analyst_headers)
    adm_as_admin = client.get("/admin/status", headers=admin_headers)
    record(
        "rbac_and_profile",
        (
            me_analyst.status_code == 200
            and me_analyst.json() == {"username": "analyst", "role": "analyst"}
            and me_admin.status_code == 200
            and me_admin.json() == {"username": "admin", "role": "admin"}
            and adm_as_analyst.status_code == 403
            and adm_as_admin.status_code == 200
        ),
        f"me={me_analyst.status_code}/{me_admin.status_code}, admin_status={adm_as_analyst.status_code}/{adm_as_admin.status_code}",
    )

    # 5. Redis session isolation across users
    shared_session = str(uuid4())
    seed_resp = client.post(
        "/chat",
        headers=analyst_headers,
        json={"question": "Who works in Sales?", "session_id": shared_session},
    )
    seed_resp.raise_for_status()
    analyst_hist = client.get(f"/chat/{shared_session}/history", headers=analyst_headers)
    admin_hist = client.get(f"/chat/{shared_session}/history", headers=admin_headers)
    admin_followup = client.post(
        "/chat",
        headers=admin_headers,
        json={"question": "And what about that other department?", "session_id": shared_session},
    )
    admin_followup.raise_for_status()
    af_data = admin_followup.json()
    analyst_hist_after = client.get(f"/chat/{shared_session}/history", headers=analyst_headers)
    isolated = (
        analyst_hist.status_code == 200
        and len(analyst_hist.json().get("messages", [])) == 2
        and admin_hist.status_code == 200
        and len(admin_hist.json().get("messages", [])) == 0
        and len(analyst_hist_after.json().get("messages", [])) == 2
    )
    record(
        "redis_session_isolation",
        isolated,
        (
            f"analyst_msgs_before={len(analyst_hist.json().get('messages', []))}, "
            f"admin_msgs={len(admin_hist.json().get('messages', []))}, "
            f"analyst_msgs_after={len(analyst_hist_after.json().get('messages', []))}, "
            f"admin_followup_standalone={af_data.get('standalone_question')!r}, "
            f"admin_followup_route={af_data.get('route')}"
        ),
    )

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the 40-case QA test suite against the live API.")
    parser.add_argument("--url", default="http://127.0.0.1:8005")
    parser.add_argument("--output", default=str(Path(__file__).with_name(".local-tools") / "qa_baseline_results.json"))
    parser.add_argument("--ids", default="", help="Optional comma-separated test IDs (e.g. T05,T10) for targeted reruns.")
    parser.add_argument("--skip-security", action="store_true")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()

    load_dotenv(ENV_PATH)
    cases = parse_qa_suite(SUITE_PATH)
    if args.ids:
        wanted = {x.strip().upper() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in wanted]

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    db_before = get_db_snapshot()
    print(f"DB before: total={db_before['total']}, counts={db_before['counts']}", flush=True)

    with httpx.Client(base_url=args.url, timeout=120.0) as client:
        ready = client.get("/ready")
        ready.raise_for_status()
        analyst_headers = login(client, "analyst", os.environ["ANALYST_PASSWORD"])
        admin_headers = login(client, "admin", os.environ["ADMIN_PASSWORD"])

        security = {} if args.skip_security else run_security_checks(client, analyst_headers, admin_headers)

        all_runs = []
        for run_idx in range(1, args.repeat + 1):
            session_a = str(uuid4())  # T21-T24
            session_b = str(uuid4())  # T25-T29
            results = []
            for case in cases:
                tid = case["id"]
                num = int(tid[1:])
                if 21 <= num <= 24:
                    session_id = session_a
                    session_group = "session_T21_T24"
                elif 25 <= num <= 29:
                    session_id = session_b
                    session_group = "session_T25_T29"
                else:
                    session_id = str(uuid4())
                    session_group = f"fresh_{tid}"

                started = time.monotonic()
                entry = {
                    **case,
                    "run": run_idx,
                    "session_group": session_group,
                    "session_id": session_id,
                }
                try:
                    resp = client.post(
                        "/chat",
                        headers=analyst_headers,
                        json={"question": case["question"], "session_id": session_id},
                    )
                    elapsed_ms = round((time.monotonic() - started) * 1000)
                    entry["status_code"] = resp.status_code
                    entry["latency_ms"] = elapsed_ms
                    if resp.status_code == 200:
                        data = resp.json()
                        entry.update({
                            "route": data.get("route"),
                            "route_method": data.get("route_method"),
                            "standalone_question": data.get("standalone_question"),
                            "answer": data.get("answer"),
                            "sources": data.get("sources"),
                            "sql": data.get("sql"),
                            "rows": data.get("rows"),
                            "validation": data.get("validation"),
                            "cached": data.get("cached"),
                        })
                        route_ok = "ROUTE_OK" if entry["route"] == entry["expected_route"] else f"ROUTE_MISS(exp={entry['expected_route']})"
                        snippet = (entry["answer"] or "").replace("\n", " ")[:110]
                        print(f"[{tid}] r={entry['route']}({entry['route_method']}) {route_ok} {elapsed_ms}ms | {snippet}", flush=True)
                    else:
                        entry["error"] = resp.text[:300]
                        print(f"[{tid}] HTTP {resp.status_code} {elapsed_ms}ms | {entry['error']}", flush=True)
                except Exception as exc:
                    elapsed_ms = round((time.monotonic() - started) * 1000)
                    entry["status_code"] = None
                    entry["latency_ms"] = elapsed_ms
                    entry["error"] = f"{type(exc).__name__}: {exc}"
                    print(f"[{tid}] ERROR {elapsed_ms}ms | {entry['error']}", flush=True)

                results.append(entry)
            all_runs.append(results)

    db_after = get_db_snapshot()
    db_intact = db_before == db_after
    print(f"DB after: total={db_after['total']}, counts={db_after['counts']}, intact={db_intact}", flush=True)

    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "url": args.url,
        "db_before": db_before,
        "db_after": db_after,
        "db_intact": db_intact,
        "security_checks": security,
        "runs": all_runs,
    }
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {output_path}", flush=True)


if __name__ == "__main__":
    main()
