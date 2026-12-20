import json

import psycopg

from database import execute_read_only_query
from magnitude_client import ModelReplyError, request_sql, request_sql_answer
from sql_guardrails import is_write_request, validate_sql


def run_sql_analytics(question):
    if is_write_request(question):
        return {"answer": "Only read-only SQL operations are supported.", "rows": [], "executed": False}

    try:
        reply = json.loads(request_sql(question))
    except (ModelReplyError, json.JSONDecodeError):
        return {"answer": "The analytics model is temporarily unavailable. Please try again.", "rows": [], "executed": False}

    query = validate_sql(reply.get("sql")) if isinstance(reply, dict) else None
    if query is None:
        return {"answer": "I could not generate a valid query for the available employee data.", "rows": [], "executed": False}
    try:
        rows = execute_read_only_query(query)
    except (psycopg.ProgrammingError, psycopg.errors.QueryCanceled):
        return {"answer": "The generated query could not run. Please rephrase the question.", "rows": [], "executed": False}
    if rows is None:
        return {"answer": "I could not generate a valid query for the available employee data.", "rows": [], "executed": False}
    if not rows:
        return {"answer": "No matching records were found.", "sql": query, "rows": [], "executed": True}

    try:
        reply = json.loads(request_sql_answer(question, rows))
        answer = reply.get("answer") if isinstance(reply, dict) else None
    except (ModelReplyError, json.JSONDecodeError):
        answer = None

    if not isinstance(answer, str) or not answer.strip():
        answer = "Database result: " + json.dumps(rows, default=str)

    return {"answer": answer, "sql": query, "rows": rows, "executed": True}
