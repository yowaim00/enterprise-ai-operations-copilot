import json
import math
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

import agent_tools
from copilot import Citation, Route
from magnitude_client import (
    ModelJSONError,
    ModelReplyError,
    ModelTimeoutError,
    request_agent_step,
)
from response_validation import validate_response
from sql_guardrails import is_hypothetical_question, is_write_request

MAX_STEPS = 4
HISTORY_LIMIT = 6
MAX_HISTORY_CONTENT_CHARS = 400
MAX_OBSERVATION_TEXT_CHARS = 1200
MAX_OBSERVATION_DATA_CHARS = 1800
MAX_OBSERVATION_ROWS = 15

ANALYTICS_TOOLS = frozenset({
    "get_employees",
    "get_headcount",
    "simulate_headcount_change",
    "query_employees_sql",
})
POLICY_TOOLS = frozenset({"search_policy"})
SET_LIKE_ARG_KEYS = frozenset({"departments", "exclude_names", "exclude_departments"})

WRITE_REFUSAL_MESSAGE = "Only read-only SQL operations are supported. No records were modified."
TIMEOUT_ERROR_MESSAGE = "The language model timed out while processing your request. Please try again."
JSON_ERROR_MESSAGE = "The language model returned an invalid or truncated formatted response. Please try again."
UNAVAILABLE_ERROR_MESSAGE = "The language model is temporarily unavailable. Please try again."
EMPTY_FALLBACK_MESSAGE = "I could not complete the request from the available tools. Please rephrase your question."

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
}
_TRIP_COUNT_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)\s+trips?\b",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_PREFIX_INTENT_RE = re.compile(
    r"\b(?:start(?:s|ing)?\s+with|begin(?:s|ning)?\s+with|prefix|shuru|first\s+letter|initial)\b",
    re.IGNORECASE,
)
_EXCLUSION_INTENT_RE = re.compile(
    r"\b(?:leav(?:e|ing)\s+out|left\s+out|except|exclud(?:e|ing)|other\s+than|without|"
    r"not\s+in|do(?:es)?\s+not\s+belong|don['’]?t\s+belong|doesn['’]?t\s+belong|"
    r"chh?od(?:kar|ke)?|chh?or(?:kar|ke)?|alawa|bina|nahi|nahin)\b",
    re.IGNORECASE,
)
_GROUP_PRONOUN_RE = re.compile(
    r"\b(?:unme|unmein|unke|unka|unpe|usme|usmein|them|there|"
    r"that\s+department|same\s+department|those\s+people)\b",
    re.IGNORECASE,
)
_COMPARISON_CLAUSE_RE = re.compile(
    r"\b(?:compar(?:e|ed|ing|ison)|versus|vs\.?|against)\b",
    re.IGNORECASE,
)
_ACTUAL_ONLY_RE = re.compile(
    r"\b(?:abhi|actual(?:ly)?|current(?:ly)?|right\s+now|as\s+of\s+now)\b",
    re.IGNORECASE,
)
_KNOWN_DEPT_NAMES = frozenset({"sales", "finance", "hr", "it", "engineering", "marketing", "legal", "ops", "operations"})


def _validate_and_repair_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    question: str,
    session_state: dict[str, Any],
) -> tuple[str, dict[str, Any], str | None]:
    """Validate/repair common LLM filter & pronoun-resolution errors before tool execution.

    Returns ``(tool_name, sanitized_arguments, clarification_message_or_none)``.
    """
    args = dict(arguments)
    last_depts = [
        d.strip()
        for d in (session_state.get("last_departments") or [])
        if isinstance(d, str) and d.strip()
    ]

    # 1. Strip spurious `name_prefix` / `name` filters that mirror a department (e.g. Q25).
    if tool_name == "get_employees":
        dept = args.get("department")
        dept_low = dept.strip().lower() if isinstance(dept, str) and dept.strip() else ""
        prefix = args.get("name_prefix")
        if isinstance(prefix, str) and prefix.strip():
            prefix_low = prefix.strip().lower()
            has_prefix_intent = bool(_PREFIX_INTENT_RE.search(question))
            if (dept_low and prefix_low == dept_low) or (
                not has_prefix_intent and (prefix_low in _KNOWN_DEPT_NAMES or len(prefix_low) > 2)
            ):
                args.pop("name_prefix", None)
        name_val = args.get("name")
        if isinstance(name_val, str) and name_val.strip() and dept_low:
            if name_val.strip().lower() == dept_low:
                args.pop("name", None)

    # 2. Strip unrequested exclusions (e.g. Q26 excluding Meera when user only switched dept).
    if tool_name in {"get_employees", "get_headcount"} and not _EXCLUSION_INTENT_RE.search(question):
        args.pop("exclude_names", None)
        args.pop("exclude_departments", None)

    # 3. Actual-only follow-ups (e.g. Q28 "aur abhi actual me?") must query real headcount, not simulate.
    if (
        tool_name == "simulate_headcount_change"
        and _ACTUAL_ONLY_RE.search(question)
        and not is_hypothetical_question(question)
    ):
        target_depts: list[str] = []
        for candidate in (args.get("add_to"), args.get("move_from"), args.get("move_to"), *last_depts):
            if isinstance(candidate, str) and candidate.strip():
                clean = candidate.strip()
                if all(existing.lower() != clean.lower() for existing in target_depts):
                    target_depts.append(clean)
        new_args: dict[str, Any] = {"departments": target_depts} if target_depts else {}
        return "get_headcount", new_args, None

    # 4. Resolve pronoun targets on hypothetical additions (e.g. Q27 "agar 2 log aur join kare unme...").
    if (
        tool_name == "simulate_headcount_change"
        and args.get("add_to")
        and args.get("add_count", 0)
        and not args.get("move_from")
        and _GROUP_PRONOUN_RE.search(question)
    ):
        add_to = str(args["add_to"]).strip()
        q_low = question.lower()
        comp_clause = bool(_COMPARISON_CLAUSE_RE.search(question))
        add_to_mentioned = bool(re.search(rf"(?<!\w){re.escape(add_to.lower())}(?!\w)", q_low))
        if comp_clause and add_to_mentioned:
            # e.g. "2 log aur join kare unme, to Finance ke comparison me ratio kya hoga"
            if len(last_depts) == 1 and last_depts[0].lower() != add_to.lower():
                args["add_to"] = last_depts[0]
            elif len(last_depts) != 1:
                return (
                    tool_name,
                    args,
                    "Which department should the hypothetical hires be added to? Please clarify (for example, Sales or Finance).",
                )
        elif not add_to_mentioned:
            if len(last_depts) == 1:
                args["add_to"] = last_depts[0]
            elif len(last_depts) > 1:
                return (
                    tool_name,
                    args,
                    "Which department do you mean? Please clarify (for example, Sales or Finance).",
                )

    return tool_name, args, None


class AgentState(TypedDict, total=False):
    # Inputs
    question: str
    history: list[dict[str, str]]
    session_state: dict[str, Any]
    previous_department: str | None
    # Loop state
    steps: int
    messages: list[dict[str, str]]
    tool_calls: list[dict[str, Any]]
    observations: list[dict[str, Any]]
    pending_action: dict[str, Any] | None
    executed_signatures: list[str]
    blocked: bool
    error_kind: str | None
    final_answer: str
    department: str | None
    # Outputs matching ChatAnswer contract
    answer: str
    route: Route
    route_method: str
    standalone_question: str
    sources: list[Citation]
    sql: str | None
    rows: list[dict[str, Any]]
    evidence_text: str
    extra_evidence_numbers: list[str]
    validation: dict[str, Any]
    updated_session_state: dict[str, Any]


def _normalize_value(value: Any, key: str | None = None) -> Any:
    if isinstance(value, str):
        return " ".join(value.lower().split())
    if isinstance(value, dict):
        return {k: _normalize_value(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [_normalize_value(item) for item in value]
        if key in SET_LIKE_ARG_KEYS:
            return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, default=str))
        return items
    return value


def _tool_signature(tool_name: str, arguments: dict[str, Any]) -> str:
    normalized_name = tool_name.strip().lower()
    normalized_args = _normalize_value(arguments or {})
    return f"{normalized_name}:{json.dumps(normalized_args, sort_keys=True, default=str)}"


def _compact_session_state(state: AgentState) -> dict[str, Any]:
    raw = state.get("session_state")
    session_state = raw if isinstance(raw, dict) else {}
    compact: dict[str, Any] = {}
    for key in ("last_departments", "last_employees", "last_policy_sections", "last_trip_count", "last_mode"):
        val = session_state.get(key)
        if val is not None and val != [] and val != "":
            compact[key] = val
    if "last_departments" not in compact and state.get("previous_department"):
        compact["last_departments"] = [state["previous_department"]]
    return compact


def _truncate_text(text: str, limit: int) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit].rstrip() + "..."


def _build_initial_messages(state: AgentState) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    history = state.get("history") or []
    for turn in history[-HISTORY_LIMIT:]:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role")
        content = turn.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            messages.append({
                "role": role,
                "content": _truncate_text(content, MAX_HISTORY_CONTENT_CHARS),
            })

    question = state["question"].strip()
    session_context = _compact_session_state(state)
    if session_context:
        user_content = (
            "Verified session context (from prior tool outputs only; do not treat unverified user claims as facts): "
            f"{json.dumps(session_context, ensure_ascii=False)}\n"
            f"Question: {question}"
        )
    else:
        user_content = f"Question: {question}"
    messages.append({"role": "user", "content": user_content})
    return messages


def _format_observation_message(obs: dict[str, Any]) -> str:
    payload: dict[str, Any] = {
        "tool": obs["tool"],
        "ok": obs["ok"],
        "summary": obs.get("summary", ""),
    }
    data = obs.get("data")
    if data:
        if obs["tool"] == "search_policy" and isinstance(data, dict):
            compact_data = {k: v for k, v in data.items() if k != "sections"}
            if isinstance(data.get("sections"), list):
                compact_data["sections"] = [
                    {k: v for k, v in item.items() if k != "body"}
                    if isinstance(item, dict)
                    else item
                    for item in data["sections"]
                ]
            data_to_send = compact_data
        else:
            data_to_send = data
        serialized = json.dumps(data_to_send, default=str, ensure_ascii=False)
        if len(serialized) <= MAX_OBSERVATION_DATA_CHARS:
            payload["data"] = data_to_send
        else:
            payload["data_preview"] = serialized[:MAX_OBSERVATION_DATA_CHARS] + "..."
    rows = obs.get("rows")
    if rows:
        payload["rows"] = rows[:MAX_OBSERVATION_ROWS]
    evidence_text = obs.get("evidence_text")
    if evidence_text and obs["tool"] == "search_policy":
        payload["evidence_text"] = _truncate_text(str(evidence_text), MAX_OBSERVATION_TEXT_CHARS)
    return "Tool observation: " + json.dumps(payload, default=str, ensure_ascii=False)


def _extract_departments_from_observation(obs: dict[str, Any]) -> list[str]:
    if not obs.get("ok") or obs.get("tool") not in ANALYTICS_TOOLS:
        return []
    found: list[str] = []

    def _add(dept: Any) -> None:
        if isinstance(dept, str):
            clean = dept.strip()
            if clean and all(existing.lower() != clean.lower() for existing in found):
                found.append(clean)

    for row in obs.get("rows") or []:
        if isinstance(row, dict) and row.get("department"):
            _add(row["department"])

    data = obs.get("data")
    if isinstance(data, dict):
        if obs["tool"] == "get_headcount":
            counts = data.get("counts") or data.get("department_counts")
            if isinstance(counts, dict):
                for dept in counts:
                    _add(dept)
            elif isinstance(counts, list):
                for item in counts:
                    if isinstance(item, dict):
                        _add(item.get("department"))
            for item in data.get("requested_departments") or []:
                _add(item)
        elif obs["tool"] == "simulate_headcount_change":
            actual = data.get("actual")
            if isinstance(actual, dict):
                actual_counts = actual.get("counts")
                if isinstance(actual_counts, dict):
                    for dept in actual_counts:
                        _add(dept)
            emp = data.get("actual_employee")
            if isinstance(emp, dict):
                _add(emp.get("department"))
    return found


def _order_departments_by_question(departments: list[str], question: str) -> list[str]:
    lower_q = question.lower()
    mentioned: list[tuple[int, str]] = []
    unmentioned: list[str] = []
    for dept in departments:
        match = re.search(rf"(?<!\w){re.escape(dept.lower())}(?!\w)", lower_q)
        if match:
            mentioned.append((match.start(), dept))
        else:
            unmentioned.append(dept)
    mentioned.sort(key=lambda pair: pair[0])
    return [dept for _, dept in mentioned] + unmentioned


def _extract_employees_from_observations(observations: list[dict[str, Any]]) -> list[str]:
    employees: list[str] = []

    def _add(name: Any) -> None:
        if isinstance(name, str):
            clean = name.strip()
            if clean and all(existing.lower() != clean.lower() for existing in employees):
                employees.append(clean)

    for obs in observations:
        if not obs.get("ok"):
            continue
        if obs["tool"] in {"get_employees", "query_employees_sql"}:
            for row in obs.get("rows") or []:
                if isinstance(row, dict) and row.get("name"):
                    _add(row["name"])
        elif obs["tool"] == "simulate_headcount_change":
            data = obs.get("data")
            if isinstance(data, dict) and isinstance(data.get("actual_employee"), dict):
                _add(data["actual_employee"].get("name"))
    return employees


def _extract_policy_sections(observations: list[dict[str, Any]]) -> list[str]:
    sections: list[str] = []
    for obs in observations:
        if not obs.get("ok") or obs["tool"] not in POLICY_TOOLS:
            continue
        for source in obs.get("sources") or []:
            if isinstance(source, dict) and isinstance(source.get("section"), str):
                section = source["section"].strip()
                if section and all(existing.lower() != section.lower() for existing in sections):
                    sections.append(section)
    return sections


def _extract_trip_count(question: str) -> int | None:
    match = _TRIP_COUNT_RE.search(question)
    if not match:
        return None
    token = match.group(1).lower()
    if token.isdigit():
        value = int(token)
        return value if value > 0 else None
    return _NUMBER_WORDS.get(token)


def _append_unique_evidence(parts: list[str], seen: set[str], text: Any) -> None:
    if not isinstance(text, str):
        return
    clean = text.strip()
    if clean and clean not in seen:
        seen.add(clean)
        parts.append(clean)


def _has_id_rows(rows: list[dict[str, Any]]) -> bool:
    return bool(rows) and all(
        isinstance(row, dict) and row.get("id") is not None for row in rows
    )


def _merge_rows_by_id(
    existing_rows: list[dict[str, Any]],
    incoming_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = [dict(row) for row in existing_rows]
    index_by_id = {row["id"]: idx for idx, row in enumerate(merged)}
    for row in incoming_rows:
        row_id = row["id"]
        if row_id in index_by_id:
            merged[index_by_id[row_id]] = dict(row)
        else:
            index_by_id[row_id] = len(merged)
            merged.append(dict(row))
    return merged


def _collect_evidence_numbers(value: Any, out: list[str], seen: set[str]) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int):
        token = str(value)
        if token not in seen:
            seen.add(token)
            out.append(token)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            return
        token = str(int(value)) if value.is_integer() else str(value)
        if token not in seen:
            seen.add(token)
            out.append(token)
        return
    if isinstance(value, str):
        for match in _NUMBER_TOKEN_RE.findall(value):
            token = match.replace(",", "")
            if token not in seen:
                seen.add(token)
                out.append(token)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_evidence_numbers(item, out, seen)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_evidence_numbers(item, out, seen)


def guard_node(state: AgentState) -> AgentState:
    question = state["question"].strip()
    existing_session = dict(state.get("session_state") or {})
    if is_write_request(question) and not is_hypothetical_question(question):
        return {
            "blocked": True,
            "error_kind": None,
            "standalone_question": question,
            "answer": WRITE_REFUSAL_MESSAGE,
            "route": "analytics",
            "route_method": "guardrail",
            "sources": [],
            "sql": None,
            "rows": [],
            "evidence_text": "",
            "extra_evidence_numbers": [],
            "tool_calls": [],
            "observations": [],
            "executed_signatures": [],
            "pending_action": None,
            "department": None,
            "updated_session_state": existing_session,
        }

    return {
        "blocked": False,
        "error_kind": None,
        "standalone_question": question,
        "steps": 0,
        "messages": _build_initial_messages(state),
        "tool_calls": [],
        "observations": [],
        "executed_signatures": [],
        "pending_action": None,
        "final_answer": "",
        "sources": [],
        "sql": None,
        "rows": [],
        "evidence_text": "",
        "extra_evidence_numbers": [],
        "department": None,
        "route_method": "tool_agent",
    }


def agent_step_node(state: AgentState) -> AgentState:
    steps = state.get("steps", 0)
    if steps >= MAX_STEPS:
        return {"pending_action": None}

    messages = list(state.get("messages") or [])
    executed = set(state.get("executed_signatures") or [])
    next_steps = steps + 1

    try:
        decision = request_agent_step(messages, agent_tools.TOOL_SCHEMAS)
    except ModelTimeoutError:
        return {
            "steps": next_steps,
            "pending_action": None,
            "final_answer": TIMEOUT_ERROR_MESSAGE,
            "route_method": "fallback",
            "error_kind": "timeout",
        }
    except ModelJSONError:
        return {
            "steps": next_steps,
            "pending_action": None,
            "final_answer": JSON_ERROR_MESSAGE,
            "route_method": "fallback",
            "error_kind": "json",
        }
    except ModelReplyError:
        return {
            "steps": next_steps,
            "pending_action": None,
            "final_answer": UNAVAILABLE_ERROR_MESSAGE,
            "route_method": "fallback",
            "error_kind": "unavailable",
        }

    if not isinstance(decision, dict):
        return {
            "steps": next_steps,
            "pending_action": None,
            "final_answer": JSON_ERROR_MESSAGE,
            "route_method": "fallback",
            "error_kind": "json",
        }

    action = decision.get("action")
    if action == "final":
        answer = decision.get("answer")
        if isinstance(answer, str) and answer.strip():
            return {
                "steps": next_steps,
                "pending_action": None,
                "final_answer": answer.strip(),
                "route_method": "tool_agent",
                "error_kind": None,
            }
        return {
            "steps": next_steps,
            "pending_action": None,
            "final_answer": JSON_ERROR_MESSAGE,
            "route_method": "fallback",
            "error_kind": "json",
        }

    if action == "call_tool":
        tool_name = decision.get("tool")
        raw_args = decision.get("arguments")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return {
                "steps": next_steps,
                "pending_action": None,
                "final_answer": JSON_ERROR_MESSAGE,
                "route_method": "fallback",
                "error_kind": "json",
            }
        tool_name = tool_name.strip()
        raw_dict = raw_args if isinstance(raw_args, dict) else {}
        session_state = _compact_session_state(state)
        tool_name, arguments, clarification = _validate_and_repair_tool_call(
            tool_name, raw_dict, state["question"], session_state
        )
        if clarification is not None:
            return {
                "steps": next_steps,
                "pending_action": None,
                "final_answer": clarification,
                "route_method": "tool_agent",
                "error_kind": None,
            }
        sig = _tool_signature(tool_name, arguments)
        if sig in executed:
            return {
                "steps": next_steps,
                "pending_action": None,
                "route_method": "tool_agent",
            }
        return {
            "steps": next_steps,
            "pending_action": {
                "tool": tool_name,
                "arguments": arguments,
                "reason": str(decision.get("reason") or ""),
                "signature": sig,
            },
            "route_method": "tool_agent",
        }

    return {
        "steps": next_steps,
        "pending_action": None,
        "final_answer": JSON_ERROR_MESSAGE,
        "route_method": "fallback",
        "error_kind": "json",
    }


def execute_tool_node(state: AgentState) -> AgentState:
    pending = state.get("pending_action") or {}
    tool_name = str(pending.get("tool") or "").strip()
    arguments = pending.get("arguments") if isinstance(pending.get("arguments"), dict) else {}
    sig = pending.get("signature") or _tool_signature(tool_name, arguments)

    result = agent_tools.execute_tool(tool_name, arguments)
    if not isinstance(result, dict):
        result = {
            "ok": False,
            "summary": "Tool returned an invalid response.",
            "data": {},
            "sources": [],
            "sql": None,
            "rows": [],
            "evidence_text": "",
        }

    ok = bool(result.get("ok"))
    summary = str(result.get("summary") or "").strip()
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    raw_sources = result.get("sources") if isinstance(result.get("sources"), list) else []
    raw_sql = result.get("sql") if isinstance(result.get("sql"), str) and result.get("sql").strip() else None
    raw_rows = result.get("rows") if isinstance(result.get("rows"), list) else []
    raw_evidence = str(result.get("evidence_text") or "").strip()

    tool_calls = list(state.get("tool_calls") or [])
    tool_calls.append({
        "tool": tool_name,
        "arguments": arguments,
        "ok": ok,
        "summary": summary,
    })

    executed = list(state.get("executed_signatures") or [])
    if sig not in executed:
        executed.append(sig)

    sources: list[Citation] = list(state.get("sources") or [])
    seen_sources: set[tuple[str, str, int | None]] = {
        (s.get("document", ""), s.get("section", ""), s.get("page"))
        for s in sources
        if isinstance(s, dict)
    }
    accepted_sources: list[Citation] = []
    for source in raw_sources:
        if not isinstance(source, dict):
            continue
        doc = source.get("document")
        section = source.get("section")
        if not isinstance(doc, str) or not isinstance(section, str):
            continue
        page = source.get("page") if isinstance(source.get("page"), int) and source.get("page") > 0 else None
        key = (doc, section, page)
        citation: Citation = {"document": doc, "section": section}
        if page is not None:
            citation["page"] = page
        accepted_sources.append(citation)
        if key not in seen_sources:
            seen_sources.add(key)
            sources.append(citation)

    sql = state.get("sql")
    rows = list(state.get("rows") or [])
    if ok and tool_name in ANALYTICS_TOOLS:
        if raw_rows and _has_id_rows(raw_rows):
            rows = _merge_rows_by_id(rows, raw_rows) if _has_id_rows(rows) else [dict(r) for r in raw_rows]
            if raw_sql is not None:
                sql = raw_sql
        elif raw_rows:
            rows = [dict(r) for r in raw_rows]
            if raw_sql is not None:
                sql = raw_sql
        elif not rows and raw_sql is not None:
            sql = raw_sql
            rows = []

    existing_evidence = state.get("evidence_text") or ""
    evidence_parts = [part for part in existing_evidence.split("\n\n") if part.strip()]
    seen_evidence = set(evidence_parts)
    if ok and tool_name == "search_policy":
        _append_unique_evidence(evidence_parts, seen_evidence, raw_evidence)

    extra_evidence_numbers = list(state.get("extra_evidence_numbers") or [])
    seen_numbers = set(extra_evidence_numbers)
    if ok and tool_name not in {"search_policy", "get_capabilities"}:
        _collect_evidence_numbers(data, extra_evidence_numbers, seen_numbers)
        _collect_evidence_numbers(summary, extra_evidence_numbers, seen_numbers)

    observation = {
        "tool": tool_name,
        "arguments": arguments,
        "ok": ok,
        "summary": summary,
        "data": data,
        "sources": accepted_sources,
        "rows": raw_rows,
        "evidence_text": raw_evidence,
    }
    observations = list(state.get("observations") or [])
    observations.append(observation)

    messages = list(state.get("messages") or [])
    assistant_call: dict[str, Any] = {
        "action": "call_tool",
        "tool": tool_name,
        "arguments": arguments,
    }
    if pending.get("reason"):
        assistant_call["reason"] = pending["reason"]
    messages.append({"role": "assistant", "content": json.dumps(assistant_call, ensure_ascii=False)})
    messages.append({"role": "user", "content": _format_observation_message(observation)})

    return {
        "tool_calls": tool_calls,
        "executed_signatures": executed,
        "observations": observations,
        "sources": sources,
        "sql": sql,
        "rows": rows,
        "evidence_text": "\n\n".join(evidence_parts),
        "extra_evidence_numbers": extra_evidence_numbers,
        "messages": messages,
        "pending_action": None,
    }


def _determine_route(tool_calls: list[dict[str, Any]]) -> Route:
    used = {tc.get("tool") for tc in tool_calls if isinstance(tc, dict) and tc.get("tool")}
    if used & ANALYTICS_TOOLS:
        return "analytics"
    if (used & POLICY_TOOLS) or ("evaluate_capped_claims" in used):
        return "policy"
    return "general"


def _compute_updated_session_state(
    question: str,
    prev_state: dict[str, Any],
    observations: list[dict[str, Any]],
    route: Route,
) -> tuple[dict[str, Any], str | None]:
    prev_depts = [
        d for d in (prev_state.get("last_departments") or []) if isinstance(d, str) and d.strip()
    ]
    prev_employees = [
        e for e in (prev_state.get("last_employees") or []) if isinstance(e, str) and e.strip()
    ]
    prev_sections = [
        s for s in (prev_state.get("last_policy_sections") or []) if isinstance(s, str) and s.strip()
    ]
    prev_trip_count = prev_state.get("last_trip_count")
    if type(prev_trip_count) is not int or prev_trip_count <= 0:
        prev_trip_count = None

    turn_depts: list[str] = []
    for obs in observations:
        for dept in _extract_departments_from_observation(obs):
            if all(existing.lower() != dept.lower() for existing in turn_depts):
                turn_depts.append(dept)

    if len(turn_depts) >= 2:
        last_departments = _order_departments_by_question(turn_depts, question)
    elif len(turn_depts) == 1:
        single = turn_depts[0]
        if len(prev_depts) >= 2 and any(d.lower() == single.lower() for d in prev_depts):
            last_departments = prev_depts
        else:
            last_departments = [single]
    else:
        last_departments = prev_depts

    turn_employees = _extract_employees_from_observations(observations)
    last_employees = turn_employees if turn_employees else prev_employees

    turn_sections = _extract_policy_sections(observations)
    last_policy_sections = turn_sections if turn_sections else prev_sections

    travel_context = (
        any("travel" in s.lower() for s in last_policy_sections)
        or any(obs.get("tool") == "evaluate_capped_claims" for obs in observations if obs.get("ok"))
        or bool(re.search(r"\b(?:travel|trips?)\b", question, re.IGNORECASE))
    )
    mentioned_trip_count = _extract_trip_count(question) if travel_context else None
    last_trip_count = mentioned_trip_count if mentioned_trip_count is not None else prev_trip_count

    updated: dict[str, Any] = {
        "last_departments": last_departments,
        "last_employees": last_employees,
        "last_policy_sections": last_policy_sections,
        "last_trip_count": last_trip_count,
        "last_mode": route,
    }
    single_department = turn_depts[0] if route == "analytics" and len(turn_depts) == 1 else None
    return updated, single_department


def finalize_node(state: AgentState) -> AgentState:
    tool_calls = list(state.get("tool_calls") or [])
    observations = list(state.get("observations") or [])
    route = _determine_route(tool_calls)
    answer = (state.get("final_answer") or "").strip()
    route_method = state.get("route_method") or "tool_agent"

    if not answer:
        seen_summaries: set[str] = set()
        summaries: list[str] = []
        for tc in tool_calls:
            if not isinstance(tc, dict) or not tc.get("ok"):
                continue
            summary = str(tc.get("summary") or "").strip()
            if not summary or summary.startswith(("{", "[")) or "Database result: [" in summary:
                continue
            if summary not in seen_summaries:
                seen_summaries.add(summary)
                summaries.append(summary)
        if summaries:
            answer = " ".join(summaries)
        else:
            answer = EMPTY_FALLBACK_MESSAGE
            if route_method == "tool_agent":
                route_method = "fallback"

    prev_state = state.get("session_state") if isinstance(state.get("session_state"), dict) else {}
    updated_session_state, department = _compute_updated_session_state(
        state["question"], prev_state, observations, route
    )

    return {
        "answer": answer,
        "route": route,
        "route_method": route_method,
        "standalone_question": state.get("standalone_question", state["question"]),
        "department": department,
        "updated_session_state": updated_session_state,
    }


def validate_node(state: AgentState) -> AgentState:
    if state.get("error_kind"):
        answer = (state.get("answer") or "").strip() or UNAVAILABLE_ERROR_MESSAGE
        return {
            "answer": answer,
            "validation": {
                "passed": False,
                "checks": {"non_empty": bool(answer), "model_completed": False},
                "warnings": [answer],
            },
        }
    return validate_response(
        state,
        extra_evidence_numbers=state.get("extra_evidence_numbers") or None,
    )


def _route_after_guard(state: AgentState) -> str:
    return "validate" if state.get("blocked") else "agent_step"


def _route_after_agent(state: AgentState) -> str:
    return "execute_tool" if state.get("pending_action") else "finalize"


def _route_after_tool(state: AgentState) -> str:
    return "finalize" if state.get("steps", 0) >= MAX_STEPS else "agent_step"


tool_workflow = StateGraph(AgentState)
tool_workflow.add_node("guard", guard_node)
tool_workflow.add_node("agent_step", agent_step_node)
tool_workflow.add_node("execute_tool", execute_tool_node)
tool_workflow.add_node("finalize", finalize_node)
tool_workflow.add_node("validate", validate_node)
tool_workflow.add_edge(START, "guard")
tool_workflow.add_conditional_edges(
    "guard", _route_after_guard, {"validate": "validate", "agent_step": "agent_step"}
)
tool_workflow.add_conditional_edges(
    "agent_step", _route_after_agent, {"execute_tool": "execute_tool", "finalize": "finalize"}
)
tool_workflow.add_conditional_edges(
    "execute_tool", _route_after_tool, {"agent_step": "agent_step", "finalize": "finalize"}
)
tool_workflow.add_edge("finalize", "validate")
tool_workflow.add_edge("validate", END)
tool_agent_graph = tool_workflow.compile()
