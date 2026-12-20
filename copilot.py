import json
import os
import re
from typing import Literal, NotRequired, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph

from database import count_employees
from interpret_question import read_department
from magnitude_client import (
    SUPPORTED_DEPARTMENTS,
    ModelReplyError,
    request_reply,
    request_route,
)
from policy_store import find_policy_section, generate_policy_reply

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


class Citation(TypedDict):
    document: str
    section: str
    page: NotRequired[int]


class ChatState(TypedDict, total=False):
    question: str
    previous_department: str | None
    route: Route
    route_method: str
    department: str
    answer: str
    sources: list[Citation]


def keyword_score(question: str, weights: dict[str, int]) -> int:
    return sum(points for pattern, points in weights.items() if re.search(pattern, question))


def heuristic_route(state: ChatState) -> ChatState | None:
    question = state["question"].lower()
    words = set(re.findall(r"[a-z]+", question))
    mentioned = [name for name in SUPPORTED_DEPARTMENTS if name.lower() in words]

    policy_score = keyword_score(question, POLICY_WEIGHTS)
    analytics_score = keyword_score(question, ANALYTICS_WEIGHTS) + 2 * len(mentioned)
    if policy_score >= 4 and policy_score >= analytics_score:
        return {"route": "policy"}

    if analytics_score - policy_score >= 2:
        if len(mentioned) > 1:
            return {"route": "general"}

        count_words = {"employee", "employees", "headcount", "staff", "kitne", "count", "people"}
        follow_up = question.startswith(("what about ", "and ", "aur "))
        previous_department = state.get("previous_department")
        asks_count = bool(words.intersection(count_words)) or "how many" in question
        if mentioned and (asks_count or (follow_up and previous_department)):
            return {"route": "analytics", "department": mentioned[0]}
        if follow_up and not mentioned and previous_department and "headcount" in words:
            return {"route": "analytics", "department": previous_department}

    if policy_score - analytics_score >= 1 and policy_score >= 2:
        return {"route": "policy"}

    return None


def route_question(state: ChatState) -> ChatState:
    decision = heuristic_route(state)
    if decision is not None:
        decision["route_method"] = "heuristic"
        return decision

    question = state["question"]

    if os.getenv("USE_LOCAL_MODEL") == "1":
        try:
            data = json.loads(request_route(question))
            route = data.get("route") if isinstance(data, dict) else None

            if route in ("policy", "general"):
                return {"route": route, "route_method": "llm"}

            if route == "analytics":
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
    department = state["department"]
    count = count_employees(department)
    return {"answer": f"{department} headcount: {count}", "sources": []}


def answer_policy(state: ChatState) -> ChatState:
    if os.getenv("USE_SEMANTIC_POLICY") == "1":
        try:
            with psycopg.connect(connect_timeout=5) as connection:
                result = generate_policy_reply(state["question"], connection)
        except (ModelReplyError, json.JSONDecodeError):
            return {"answer": "The policy model is temporarily unavailable. Please try again.", "sources": []}

        if result is None:
            return {"answer": "I could not find this information in the provided policies.", "sources": []}

        answer, row = result
        document, section, _, page, _ = row
        citation: Citation = {"document": document, "section": section}
        if page:
            citation["page"] = page
        return {"answer": answer, "sources": [citation]}

    section = find_policy_section(state["question"])
    if section is None:
        return {"answer": "Which policy do you mean? Try Annual Leave or Sick Leave.", "sources": []}

    citation: Citation = {"document": section.document, "section": section.section}
    if section.page is not None:
        citation["page"] = section.page
    return {"answer": section.text, "sources": [citation]}


def answer_general(state: ChatState) -> ChatState:
    return {"answer": "Ask about Sales or Finance headcount, leave, or reimbursements.", "sources": []}


def select_route(state: ChatState) -> Route:
    return state["route"]


workflow = StateGraph(ChatState)
workflow.add_node("classify", route_question)
workflow.add_node("analytics", answer_analytics)
workflow.add_node("policy", answer_policy)
workflow.add_node("general", answer_general)
workflow.add_edge(START, "classify")
workflow.add_conditional_edges(
    "classify", select_route, {"analytics": "analytics", "policy": "policy", "general": "general"}
)
workflow.add_edge("analytics", END)
workflow.add_edge("policy", END)
workflow.add_edge("general", END)
chat_graph = workflow.compile()
