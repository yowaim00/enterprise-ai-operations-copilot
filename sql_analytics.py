import json
import re

import psycopg

from sqlglot import exp

from database import execute_read_only_query
from magnitude_client import ModelReplyError, request_sql
from response_validation import department_counts, describe_rows
from sql_guardrails import ALLOWED_SCHEMA, has_employee_data_intent, is_write_request, parse_select, validate_sql

_AVAILABLE_COLUMNS_TEXT = ", ".join(ALLOWED_SCHEMA["employees"].keys())

_KNOWN_DEPARTMENTS = re.compile(r"\b(?:sales|finance)\b", re.IGNORECASE)
_AGGREGATION_HINT = re.compile(
    r"\b(?:highest|lowest|most|least|largest|smallest|biggest|top|bottom|each|every|all|per|average|avg|compare|comparison|percentage|percent)\b",
    re.IGNORECASE,
)
_EXPLICIT_DEMONSTRATIVE_DEPT = re.compile(
    r"(?<!\bwhat\s)(?<!\bwhich\s)(?<!\bwho\s)"
    r"\b(?:us|uss|woh|wo|iss|that|this|same|other|another|first|second|third|last|previous)\s+(?:department|dept|team)\b"
    r"|\bis\s+(?:department|dept|team)\s+(?:mein|me|ka|ki|ke)\b",
    re.IGNORECASE,
)
_VAGUE_THE_DEPT = re.compile(
    r"\bthe\s+(?:department|dept)\b(?!\s+(?:of|with|that\s+has|having|where)\b)",
    re.IGNORECASE,
)

_SALARY_TERMS = re.compile(
    r"\b(?:salary|salaries|payroll|compensation|wages?|ctc|bonus|monthly\s+pay|annual\s+pay|"
    r"earn(?:s|ing)?|paycheck|payslip|tankha?h?|vetan|package)\b",
    re.IGNORECASE,
)
_JOIN_DATE_TERMS = re.compile(
    r"\b(?:"
    r"join(?:ing)?\s+dates?|"
    r"hire[d]?\s+dates?|"
    r"start\s+dates?|"
    r"when\s+(?:did|was|were)\b.{0,40}\b(?:join(?:ed)?|hire[d]?|onboard(?:ed)?|start(?:ed)?)|"
    r"date\b.{0,30}\b(?:joined|hired|started|onboarded)|"
    r"onboard(?:ed|ing)?(?:\s+date)?|"
    r"tenure|"
    r"kab\s+join\b|"
    r"kab\s+(?:se\s+)?kaam\b|"
    r"when\s+\w+\s+(?:joined|started)\b|"
    r"how\s+long\s+has\b.{0,40}\b(?:worked|been\s+with)\b|"
    r"join\s+kab\b|"
    r"joining\s+(?:day|month|year|time)"
    r")\b",
    re.IGNORECASE,
)
_FORBIDDEN_FAKE_ALIAS_PATTERN = re.compile(
    r"(?:leave|sick|annual|vacation|pto|salar|bonus|wage|payroll|compensation|ctc|hire_?date|join(?:ing)?_?date|start_?date|manager|boss|supervisor|claim|reimburs)",
    re.IGNORECASE,
)
_MANAGER_TERMS = re.compile(
    r"\b(?:manager|managers|supervisor|supervisors|boss|bosses|reports?\s+to|reporting\s+line|head\s+of|"
    r"manages|report\s+karta|report\s+karti|reporting\s+to)\b",
    re.IGNORECASE,
)
_PERSONAL_LEAVE_USAGE_TERMS = re.compile(
    r"\bleave\s+(?:used|taken|left|remaining|balance|history)\b"
    r"|\b(?:used|taken|already)\b.{0,25}\b(?:sick|annual|paid)?\s*leave\b"
    r"|\bsick\s+leave\b.{0,25}\b(?:used|taken|left|remaining|balance|already)\b"
    r"|\b(?:leaves?|pto|chh?utti(?:yan)?|vacation|days off)\b.{0,45}\b(?:used|taken|remaining|left|balance|bach[iae]|bache|baaki|baki)\b"
    r"|\b(?:remaining|unused|leftover|balance)\s+(?:annual\s+|sick\s+)?(?:leaves?|pto|vacation days)\b"
    r"|\b(?:chh?utti|leave|pto)\b.{0,35}\b(?:li\s+hai|le\s+chuka|le\s+chuki)\b",
    re.IGNORECASE,
)
_CARRY_FORWARD = re.compile(
    r"\b(?:carry[ -]?(?:forward|over)|roll[ -]?over|carry\s+.{0,35}\b(?:forward|over)|"
    r"transfer\s+.{0,35}\bnext\s+year|next\s+year\s+.{0,30}\b(?:transfer|carry|use))\b",
    re.I,
)

_NAME_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "since", "because", "while", "when", "where",
    "who", "whom", "whose", "what", "which", "how", "why", "is", "are", "was", "were", "do",
    "does", "did", "can", "could", "will", "would", "should", "may", "might", "please", "tell",
    "me", "my", "our", "your", "their", "his", "her", "its", "this", "that", "these", "those",
    "both", "all", "each", "every", "some", "any", "no", "not", "in", "on", "at", "of", "for",
    "to", "from", "with", "by", "as", "work", "works", "working", "team", "department", "dept",
    "company", "employee", "employees", "staff", "manager", "managers", "supervisor", "boss",
    "sales", "finance", "hr", "it", "engineering", "marketing", "legal", "operations", "ops",
    "give", "show", "list", "find", "check", "know", "about", "also", "then", "annual", "sick", "leave",
    "given", "assuming", "according", "could", "why", "when", "where", "since",
}


def _is_ambiguous_department(question):
    if _KNOWN_DEPARTMENTS.search(question):
        return False
    if _EXPLICIT_DEMONSTRATIVE_DEPT.search(question):
        return True
    if (
        _VAGUE_THE_DEPT.search(question)
        and not _extract_candidate_names(question)
        and not _AGGREGATION_HINT.search(question)
    ):
        return True
    return False


def _extract_candidate_names(question, known_db_names=()):
    candidates = []
    seen = set()

    for token in re.findall(r"\b[A-Z][a-z]+\b", question):
        low = token.lower()
        if low in _NAME_STOPWORDS or low in seen:
            continue
        seen.add(low)
        candidates.append(token)

    for db_name in known_db_names:
        low = db_name.lower()
        if low not in seen and re.search(rf"\b{re.escape(db_name)}\b", question, re.IGNORECASE):
            seen.add(low)
            candidates.append(db_name)

    return candidates


def _handle_manager_question(question):
    lookup_sql = "SELECT name, department FROM public.employees ORDER BY id LIMIT 100"
    all_rows = None
    try:
        all_rows = execute_read_only_query(lookup_sql)
    except psycopg.Error:
        all_rows = None

    if not all_rows:
        candidates = _extract_candidate_names(question)
        if candidates:
            return {
                "answer": (
                    f"Manager information is not available in the employee database "
                    f"(only {_AVAILABLE_COLUMNS_TEXT} are recorded), so I cannot confirm who manages "
                    f"{', '.join(candidates)}."
                ),
                "rows": [],
                "executed": False,
            }
        return {
            "answer": (
                f"Manager information is not available in the employee database. "
                f"Only employee {_AVAILABLE_COLUMNS_TEXT} are recorded."
            ),
            "rows": [],
            "executed": False,
        }

    by_lower = {str(row["name"]).lower(): row for row in all_rows if row.get("name")}
    candidates = _extract_candidate_names(question, known_db_names=[row["name"] for row in all_rows if row.get("name")])

    if not candidates:
        return {
            "answer": (
                f"Manager information is not available in the employee database. "
                f"Only employee {_AVAILABLE_COLUMNS_TEXT} are recorded."
            ),
            "rows": [],
            "executed": False,
        }

    found_parts = []
    missing = []
    matched_rows = []
    for candidate in candidates:
        row = by_lower.get(candidate.lower())
        if row is not None:
            matched_rows.append(row)
            found_parts.append(f"{row['name']} works in {row['department']}")
        else:
            missing.append(candidate)

    sentences = []
    if found_parts:
        sentences.append("; ".join(found_parts) + ".")
    if missing:
        verb = "is" if len(missing) == 1 else "are"
        sentences.append(f"{', '.join(missing)} {verb} not present in the available employee records.")
    sentences.append(
        f"Manager information is unavailable in the employee database (only {_AVAILABLE_COLUMNS_TEXT} are recorded)."
    )

    result = {
        "answer": " ".join(sentences),
        "rows": matched_rows,
        "executed": bool(matched_rows),
    }
    if matched_rows:
        result["sql"] = lookup_sql
    return result


def unavailable_attribute(question):
    """Detect missing HR data without a model call or a database lookup."""
    if _CARRY_FORWARD.search(question) and re.search(r"\b(?:leave|leaves|pto|vacation|days|chh?utti|unused|balance)\b", question, re.I):
        return "carry_forward", "Carry-forward rules are not available in the provided leave policies."
    if _SALARY_TERMS.search(question) and not re.search(r"\b(?:what is|define|explain|meaning of)\s+(?:a\s+)?(?:salary|payroll|compensation)\b", question, re.I):
        return "salary", "Salary information is not available in the employee database."
    if _JOIN_DATE_TERMS.search(question):
        return "join_date", "Joining dates are not available in the employee database."
    if _PERSONAL_LEAVE_USAGE_TERMS.search(question) and not re.search(r"\b(?:policy|rules?)\s+(?:for|on|about)\b", question, re.I):
        return "leave_balance", "Personal leave balances and usage are not available in the employee database."
    if _MANAGER_TERMS.search(question) and not re.search(
        r"\b(?:approval|approve|policy|reimbursement|equipment|travel|leave|said|told|explain|define)\b", question, re.I
    ):
        return "manager", "Manager information is not available in the employee database."
    return None


def _check_unavailable_attribute(question):
    missing = unavailable_attribute(question)
    if missing is None:
        return None
    attribute, answer = missing
    if attribute == "manager":
        return _handle_manager_question(question)
    if attribute == "salary":
        return {
            "answer": (
                f"Salary and compensation information is unavailable in the employee database. "
                f"Only employee {_AVAILABLE_COLUMNS_TEXT} are recorded."
            ),
            "rows": [],
            "executed": False,
        }

    if attribute == "join_date":
        return {
            "answer": (
                f"Joining date and hire date information is unavailable in the employee database. "
                f"Only employee {_AVAILABLE_COLUMNS_TEXT} are recorded."
            ),
            "rows": [],
            "executed": False,
        }

    if attribute == "leave_balance":
        return {
            "answer": (
                f"Individual leave usage and personal balance records are unavailable in the employee database "
                f"(only {_AVAILABLE_COLUMNS_TEXT} are recorded). "
                "You can ask about the general sick leave or annual leave policy for standard entitlements."
            ),
            "rows": [],
            "executed": False,
        }

    return {"answer": answer, "rows": [], "executed": False}


def _format_pct(value):
    rounded = round(value, 2)
    return f"{int(rounded)}" if rounded == int(rounded) else f"{rounded:g}"


def _find_forbidden_alias(query):
    tree = parse_select(query)
    if tree is None:
        return None
    for alias in tree.find_all(exp.Alias):
        alias_name = alias.alias.strip()
        if _FORBIDDEN_FAKE_ALIAS_PATTERN.search(alias_name):
            return alias_name
    return None


def _headcount_comparison(question, query, rows):
    if not re.search(r"\b(?:compare|comparison|vs\.?|versus)\b", question, re.IGNORECASE):
        return None
    counts = department_counts(query, rows)
    if not counts:
        return None
    higher, lower = sorted(counts, key=counts.get, reverse=True)
    summary = f"{higher}: {counts[higher]}. {lower}: {counts[lower]}."
    difference = counts[higher] - counts[lower]
    if difference == 0:
        return f"{summary} Both departments have the same headcount."
    unit = "employee" if difference == 1 else "employees"
    pct_smaller = (difference * 100.0) / counts[higher]
    if counts[lower] > 0:
        pct_more = (difference * 100.0) / counts[lower]
        return (
            f"{summary} {higher} has {difference} more {unit} than {lower}. "
            f"{higher} has {_format_pct(pct_more)}% more than {lower}, "
            f"and {lower} is {_format_pct(pct_smaller)}% smaller than {higher}."
        )
    return (
        f"{summary} {higher} has {difference} more {unit} than {lower}. "
        f"{lower} is {_format_pct(pct_smaller)}% smaller than {higher}."
    )


def run_sql_analytics(question):
    if is_write_request(question):
        return {"answer": "Only read-only SQL operations are supported.", "rows": [], "executed": False}
    if not has_employee_data_intent(question):
        return {"answer": "Please ask a question about the available employee data.", "rows": [], "executed": False}
    if _is_ambiguous_department(question):
        return {
            "answer": "Which department do you mean? Please specify a department name (for example, Sales or Finance).",
            "rows": [],
            "executed": False,
        }

    unavailable = _check_unavailable_attribute(question)
    if unavailable is not None:
        return unavailable

    try:
        reply = json.loads(request_sql(question))
    except (ModelReplyError, json.JSONDecodeError):
        return {"answer": "The analytics model is temporarily unavailable. Please try again.", "rows": [], "executed": False}

    query = validate_sql(reply.get("sql")) if isinstance(reply, dict) else None
    if query is None:
        return {"answer": "I could not generate a valid query for the available employee data.", "rows": [], "executed": False}
    forbidden_alias = _find_forbidden_alias(query)
    if forbidden_alias is not None:
        return {
            "answer": (
                f"'{forbidden_alias}' is unavailable in the employee database "
                f"(only {_AVAILABLE_COLUMNS_TEXT} are recorded), so I cannot calculate or report it from employee records."
            ),
            "rows": [],
            "executed": False,
        }
    try:
        rows = execute_read_only_query(query)
    except (psycopg.ProgrammingError, psycopg.errors.QueryCanceled):
        return {"answer": "The generated query could not run. Please rephrase the question.", "rows": [], "executed": False}
    if rows is None:
        return {"answer": "I could not generate a valid query for the available employee data.", "rows": [], "executed": False}
    if not rows:
        return {"answer": "No matching records were found.", "sql": query, "rows": [], "executed": True}

    comparison = _headcount_comparison(question, query, rows)
    if comparison:
        return {"answer": comparison, "sql": query, "rows": rows, "executed": True}

    return {"answer": describe_rows(rows), "sql": query, "rows": rows, "executed": True}
