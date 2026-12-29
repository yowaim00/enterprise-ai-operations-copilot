import json
import os
import re
from typing import Any, Literal, NotRequired, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph

from database import count_employees
from db_pool import get_connection
from interpret_question import read_department
from magnitude_client import (
    SUPPORTED_DEPARTMENTS,
    ModelReplyError,
    request_general_answer,
    request_reply,
    request_rewrite,
    request_route,
)
from policy_store import find_policy_section, generate_policy_reply
from response_validation import validate_response
from sql_analytics import run_sql_analytics
from sql_guardrails import has_employee_data_intent, is_write_request

Route = Literal["analytics", "policy", "general"]

# Weighted intent scoring follows the reference project's hybrid routing approach.
# The patterns reflect the questions our local demo currently supports.
POLICY_WEIGHTS = {
    r"\b(?:policy|policies|handbook)\b": 4,
    r"\bleave\b": 2,
    r"\b(?:vacation|pto|holidays?)\b": 2,
    r"\b(?:remote|remotely)\b": 2,
    r"\b(?:sick|sickness|illness)\b": 2,
    r"\breimburs\w*\b": 2,
    r"\b(?:expenses?|benefits?)\b": 2,
    r"\bequipment\b": 2,
    r"\btravel\b": 2,
    r"\b(?:chutti|chhutti)\b": 2,
}

ANALYTICS_WEIGHTS = {
    r"\bheadcount\b": 3,
    r"\bcount\b": 2,
    r"\bhow many\b": 2,
    r"\bkitne\b": 2,
    r"\b(?:employees?|staff|people)\b": 1,
    r"\bpaid\b": 1,
}

SQL_ANALYTICS_WEIGHTS = {
    r"\bdepartments?\b": 2,
    r"\b(?:salary|salaries|payroll)\b": 3,
    r"\b(?:compare|list|average|total|names?)\b": 1,
}


class Citation(TypedDict):
    document: str
    section: str
    page: NotRequired[int]


class ChatState(TypedDict, total=False):
    question: str
    standalone_question: str
    history: list[dict[str, str]]
    previous_department: str | None
    route: Route
    route_method: str
    department: str | None
    answer: str
    sources: list[Citation]
    sql: str | None
    rows: list[dict[str, Any]]
    evidence_text: str
    validation: dict[str, Any]


def keyword_score(question: str, weights: dict[str, int]) -> int:
    return sum(points for pattern, points in weights.items() if re.search(pattern, question))


FOLLOW_UP = re.compile(r"^\s*(?:what about|what if|how about|and|same for|what of|now|aur)\b", re.IGNORECASE)
PRONOUN_REFERENCE = re.compile(
    r"\b(?:it|they|them|that|those|these|their|this one|then)\b|"
    r"\b(?:first|second|third|last|previous|other|same)\s+(?:department|one|team|group)\b|"
    r"\b(?:more|less|fewer)\s+(?:employees?|people|staff)\b",
    re.IGNORECASE,
)
DEPARTMENT_FOLLOW_UP = re.compile(r"\s*(?:what about|how about|and(?: in| for)?|same for|aur)\s+(Sales|Finance)[?!.\s]*", re.IGNORECASE)
TOPIC_RESET = re.compile(
    r"\b(?:forget|ignore|skip|drop|never\s+mind|disregard)\s+"
    r"(?:that|this|it|those|these|the\s+previous|the\s+above)\b",
    re.IGNORECASE,
)
HEADCOUNT_TERMS = re.compile(r"\b(?:employees?|staff|headcount|people|departments?)\b", re.IGNORECASE)
LEAVE_HOLIDAY_TERMS = re.compile(r"\b(?:holidays?|vacation|pto|leave)\b", re.IGNORECASE)
SPECIFIC_EMPLOYEE_LEAVE = re.compile(
    r"\b(?:has|did|does)\s+(?!i\b|we\b|a\b|an\b|the\b|any\b|each\b|every\b|our\b|my\b|employees?\b|staff\b|full[- ]time\b|anyone\b|everyone\b)[a-z]+\b.{0,40}\b(?:used|taken|use|take|remaining|left)\b|"
    r"\b(?!employee|employees|staff|company|team|department)[a-z]+'s\s+(?:remaining\s+|used\s+)?(?:sick\s+|annual\s+)?(?:leave|vacation|pto|holidays?|balance)\b",
    re.IGNORECASE,
)
AMBIGUOUS_HOLIDAY_QUESTION = re.compile(
    r"\b(?:do|can)\s+i\s+(?:have|get)\b",
    re.IGNORECASE,
)
HOLIDAY_QUALIFIERS = re.compile(
    r"\b(?:annual|sick|public|company|national|paid|vacation|pto)\b",
    re.IGNORECASE,
)
HOLIDAY_DISAMBIGUATION = (
    "Could you clarify whether you mean annual leave, sick leave, "
    "public holidays, or your remaining leave balance?"
)


def contextualize(state: ChatState) -> ChatState:
    question = state["question"]
    history = state.get("history", [])
    if not history or is_write_request(question) or TOPIC_RESET.search(question):
        return {"standalone_question": question}

    department_follow_up = DEPARTMENT_FOLLOW_UP.fullmatch(question)
    if department_follow_up:
        last_question = next((message["content"] for message in reversed(history) if message["role"] == "user"), "")
        previous = [name for name in SUPPORTED_DEPARTMENTS if re.search(rf"\b{name}\b", last_question, re.IGNORECASE)]
        if len(previous) == 1 and not FOLLOW_UP.search(last_question):
            rewritten = re.sub(rf"\b{previous[0]}\b", department_follow_up.group(1).title(), last_question, flags=re.IGNORECASE)
            return {"standalone_question": rewritten}

    needs_rewrite = FOLLOW_UP.search(question) or PRONOUN_REFERENCE.search(question) or (len(question.split()) <= 4 and question.endswith("?"))
    if needs_rewrite and os.getenv("USE_LOCAL_MODEL") == "1":
        try:
            reply = json.loads(request_rewrite(question, history))
            rewritten = reply.get("question") if isinstance(reply, dict) else None
            if isinstance(rewritten, str) and 0 < len(rewritten.strip()) <= 500:
                return {"standalone_question": rewritten.strip()}
        except (ModelReplyError, json.JSONDecodeError):
            pass
    return {"standalone_question": question}


def heuristic_route(state: ChatState) -> ChatState | None:
    question = state.get("standalone_question", state["question"]).lower()
    words = set(re.findall(r"[a-z]+", question))
    mentioned = [name for name in SUPPORTED_DEPARTMENTS if name.lower() in words]

    policy_score = keyword_score(question, POLICY_WEIGHTS)
    analytics_score = keyword_score(question, ANALYTICS_WEIGHTS) + 2 * len(mentioned)
    sql_mode = os.getenv("USE_SQL_ANALYTICS") == "1"
    if sql_mode:
        analytics_score += keyword_score(question, SQL_ANALYTICS_WEIGHTS)
        if SPECIFIC_EMPLOYEE_LEAVE.search(question):
            return {"route": "analytics"}
    if policy_score >= 4 and policy_score >= analytics_score:
        return {"route": "policy"}

    if analytics_score - policy_score >= 2:
        count_words = {"employee", "employees", "headcount", "staff", "kitne", "count", "people"}
        asks_count = bool(words.intersection(count_words)) or "how many" in question
        if len(mentioned) > 1:
            if sql_mode:
                return {"route": "analytics"}
            return {"route": "general"}

        follow_up = question.startswith(("what about ", "and ", "aur "))
        previous_department = state.get("previous_department")
        if mentioned and (asks_count or (follow_up and previous_department)):
            return {"route": "analytics", "department": mentioned[0]}
        if follow_up and not mentioned and previous_department and "headcount" in words:
            return {"route": "analytics", "department": previous_department}
        if sql_mode and not policy_score and words.intersection({
            "employee", "employees", "headcount", "staff", "department", "departments", "salary", "salaries", "payroll"
        }):
            return {"route": "analytics"}

    if policy_score - analytics_score >= 1 and policy_score >= 2:
        return {"route": "policy"}

    if (
        "how many" in question
        and LEAVE_HOLIDAY_TERMS.search(question)
        and not HEADCOUNT_TERMS.search(question)
        and not SPECIFIC_EMPLOYEE_LEAVE.search(question)
    ):
        return {"route": "policy"}

    return None


def route_question(state: ChatState) -> ChatState:
    decision = heuristic_route(state)
    sql_mode = os.getenv("USE_SQL_ANALYTICS") == "1"
    question = state.get("standalone_question", state["question"])
    if sql_mode and is_write_request(question) and (decision is None or decision["route"] != "policy"):
        return {"route": "analytics", "route_method": "heuristic"}
    if decision is not None:
        decision["route_method"] = "heuristic"
        return decision

    if os.getenv("USE_LOCAL_MODEL") == "1":
        try:
            data = json.loads(request_route(question))
            route = data.get("route") if isinstance(data, dict) else None

            if route in ("policy", "general"):
                return {"route": route, "route_method": "llm"}

            if route == "analytics":
                if sql_mode:
                    if not has_employee_data_intent(question):
                        return {"route": "general", "route_method": "guardrail"}
                    words = set(re.findall(r"[a-z]+", question.lower()))
                    mentioned = [name for name in SUPPORTED_DEPARTMENTS if name.lower() in words]
                    result: ChatState = {"route": "analytics", "route_method": "llm"}
                    if len(mentioned) == 1:
                        result["department"] = mentioned[0]
                    return result
                department = read_department(request_reply(question))
                if department:
                    return {
                        "route": "analytics",
                        "department": department,
                        "route_method": "llm",
                    }
        except (ModelReplyError, json.JSONDecodeError):
            pass

    return {"route": "general", "route_method": "fallback"}


def answer_analytics(state: ChatState) -> ChatState:
    if os.getenv("USE_SQL_ANALYTICS") == "1":
        question = state.get("standalone_question", state["question"])
        department = state.get("department")
        if department and state.get("previous_department") and question.lower().startswith(("what about ", "and ", "aur ")):
            question = f"How many employees work in {department}?"
        result = run_sql_analytics(question)
        return {
            "answer": result["answer"],
            "sources": [],
            "sql": result.get("sql"),
            "rows": result["rows"],
            "department": department if result["executed"] else None,
        }

    department = state["department"]
    count = count_employees(department)
    return {"answer": f"{department} headcount: {count}", "sources": []}


def answer_policy(state: ChatState) -> ChatState:
    question = state.get("standalone_question", state["question"])
    is_ambiguous_holiday = (
        re.search(r"\bholidays?\b", question, re.IGNORECASE)
        and not HOLIDAY_QUALIFIERS.search(question)
    )
    if is_ambiguous_holiday and AMBIGUOUS_HOLIDAY_QUESTION.search(question):
        return {"answer": HOLIDAY_DISAMBIGUATION, "sources": []}

    if os.getenv("USE_SEMANTIC_POLICY") == "1":
        try:
            with get_connection(connect_timeout=5) as connection:
                result = generate_policy_reply(question, connection)
        except (ModelReplyError, json.JSONDecodeError):
            return {"answer": "The policy model is temporarily unavailable. Please try again.", "sources": []}

        if result is None:
            if is_ambiguous_holiday:
                return {"answer": HOLIDAY_DISAMBIGUATION, "sources": []}
            return {"answer": "I could not find this information in the provided policies.", "sources": []}

        answer, rows = result
        selected_rows = rows if isinstance(rows, list) else [rows]
        citations: list[Citation] = []
        seen: set[tuple[str, str, int | None]] = set()
        evidence_parts: list[str] = []
        for row in selected_rows:
            document, section, body, page, _ = row
            key = (document, section, page or None)
            if key not in seen:
                seen.add(key)
                citation: Citation = {"document": document, "section": section}
                if page:
                    citation["page"] = page
                citations.append(citation)
                evidence_parts.append(body)
        return {"answer": answer, "sources": citations, "evidence_text": "\n\n".join(evidence_parts)}

    section = find_policy_section(question)
    if section is None:
        if is_ambiguous_holiday:
            return {"answer": HOLIDAY_DISAMBIGUATION, "sources": []}
        return {"answer": "Which policy do you mean? Try Annual Leave or Sick Leave.", "sources": []}

    citation: Citation = {"document": section.document, "section": section.section}
    if section.page is not None:
        citation["page"] = section.page
    return {"answer": section.text, "sources": [citation], "evidence_text": section.text}


def answer_general(state: ChatState) -> ChatState:
    if os.getenv("USE_LOCAL_MODEL") == "1" and state.get("route_method") != "fallback":
        try:
            reply = json.loads(request_general_answer(state["question"], state.get("history", [])))
            answer = reply.get("answer") if isinstance(reply, dict) else None
            if isinstance(answer, str) and answer.strip():
                return {"answer": answer, "sources": []}
        except (ModelReplyError, json.JSONDecodeError):
            pass
    return {"answer": "Ask about Sales or Finance headcount, leave, or reimbursements.", "sources": []}


def select_route(state: ChatState) -> Route:
    return state["route"]


workflow = StateGraph(ChatState)
workflow.add_node("contextualize", contextualize)
workflow.add_node("classify", route_question)
workflow.add_node("analytics", answer_analytics)
workflow.add_node("policy", answer_policy)
workflow.add_node("general", answer_general)
workflow.add_node("validate", validate_response)
workflow.add_edge(START, "contextualize")
workflow.add_edge("contextualize", "classify")
workflow.add_conditional_edges(
    "classify", select_route, {"analytics": "analytics", "policy": "policy", "general": "general"}
)
workflow.add_edge("analytics", "validate")
workflow.add_edge("policy", "validate")
workflow.add_edge("general", "validate")
workflow.add_edge("validate", END)
chat_graph = workflow.compile()
