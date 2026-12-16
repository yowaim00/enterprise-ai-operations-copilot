import os
import re
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from database import count_employees
from interpret_question import read_department
from magnitude_client import SUPPORTED_DEPARTMENTS, ModelReplyError, request_reply
from policy_store import find_policy_section, policy_terms

Route = Literal["analytics", "policy", "general"]


class Citation(TypedDict):
    document: str
    section: str
    page: NotRequired[int]


class ChatState(TypedDict, total=False):
    question: str
    previous_department: str | None
    route: Route
    department: str
    answer: str
    sources: list[Citation]


def route_question(state: ChatState) -> ChatState:
    question = state["question"]
    words = set(re.findall(r"[a-z]+", question.lower()))
    if "policy" in words or policy_terms(question).intersection({"leave", "annual", "sick", "reimbursement", "equipment"}):
        return {"route": "policy"}

    mentioned = [name for name in SUPPORTED_DEPARTMENTS if name.lower() in words]
    if len(mentioned) > 1:
        return {"route": "general"}
    count_words = {"employee", "employees", "headcount", "staff", "kitne", "count", "people"}
    follow_up = question.lower().startswith(("what about ", "and ", "aur "))
    if mentioned and (words.intersection(count_words) or (follow_up and state.get("previous_department"))):
        return {"route": "analytics", "department": mentioned[0]}
    if follow_up and not mentioned and state.get("previous_department") and "headcount" in words:
        return {"route": "analytics", "department": state["previous_department"]}

    if os.getenv("USE_LOCAL_MODEL") == "1":
        try:
            department = read_department(request_reply(question))
        except ModelReplyError:
            department = None
        if department:
            return {"route": "analytics", "department": department}
    return {"route": "general"}


def answer_analytics(state: ChatState) -> ChatState:
    department = state["department"]
    count = count_employees(department)
    return {"answer": f"{department} headcount: {count}", "sources": []}


def answer_policy(state: ChatState) -> ChatState:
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
