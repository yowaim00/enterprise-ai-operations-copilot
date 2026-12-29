import re
from decimal import Decimal

from sqlglot import exp

from sql_guardrails import parse_select


NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
CITATION_MARKER = re.compile(r"\[\d{1,2}\]")
SMALL_NUMBER_WORDS = {
    "one": Decimal(1),
    "two": Decimal(2),
    "three": Decimal(3),
    "four": Decimal(4),
    "five": Decimal(5),
    "six": Decimal(6),
    "seven": Decimal(7),
    "eight": Decimal(8),
    "nine": Decimal(9),
    "ten": Decimal(10),
}
NUMBER_WORD = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.IGNORECASE,
)
PRONOUN_PREFIX_WORDS = {
    "which",
    "this",
    "that",
    "any",
    "no",
    "every",
    "some",
    "each",
    "the",
    "another",
    "only",
}
NEGATION_OR_UNVERIFIED = re.compile(
    r"\b(?:"
    r"no|not|never|cannot|unable|only|without|neither|nor|"
    r"unverified|unconfirmed|unsupported|contradict\w*|incorrect|inaccurate|false|"
    r"nahi|nahin|galat"
    r")\b|\b\w+n't\b",
    re.IGNORECASE,
)


def number_list(text):
    return [Decimal(value.replace(",", "")) for value in NUMBER.findall(text)]


def numbers(text):
    return set(number_list(text))


def question_small_quantities(text):
    quantities = {
        value
        for value in numbers(text)
        if value == value.to_integral_value() and Decimal(1) <= value <= Decimal(10)
    }
    for match in NUMBER_WORD.finditer(text):
        word = match.group(1).casefold()
        if word == "one":
            preceding = re.findall(r"[a-z]+", text[: match.start()].casefold())
            if preceding and preceding[-1] in PRONOUN_PREFIX_WORDS:
                continue
        quantities.add(SMALL_NUMBER_WORDS[word])
    return quantities


def derived_policy_numbers(evidence_values, question_quantities):
    allowed = set(evidence_values)
    values = evidence_values[:50]
    for i in range(len(values)):
        left = values[i]
        for j in range(i + 1, len(values)):
            right = values[j]
            allowed.add(left + right)
            allowed.add(abs(left - right))
            allowed.add(left * right)
    allowed.update(question_quantities)
    for base in set(evidence_values):
        for qty in question_quantities:
            allowed.add(base + qty)
            allowed.add(abs(base - qty))
            allowed.add(base * qty)
    return allowed


ENTITY_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "since", "because", "while", "when", "where",
    "who", "whom", "whose", "what", "which", "how", "why", "is", "are", "was", "were", "do",
    "does", "did", "can", "could", "will", "would", "should", "may", "might", "please", "tell",
    "me", "my", "our", "your", "their", "his", "her", "its", "this", "that", "these", "those",
    "both", "all", "each", "every", "some", "any", "no", "not", "in", "on", "at", "of", "for",
    "to", "from", "with", "by", "as", "work", "works", "working", "team", "department", "dept",
    "company", "employee", "employees", "staff", "manager", "managers", "supervisor", "boss",
    "sales", "finance", "hr", "it", "engineering", "marketing", "legal", "operations", "ops",
    "give", "show", "list", "find", "check", "know", "about", "also", "then", "compare",
    "versus", "vs", "only", "exclude", "excluding", "except", "without", "dont", "don",
    "total", "count", "headcount", "percentage", "percent", "ratio", "move", "transfer",
}
PRESENCE_NEGATION = re.compile(
    r"\b(?:"
    r"not\s+(?:present|found|in|listed|recorded)|"
    r"no\s+(?:record|employee|match|data)|"
    r"doesn['’]?t\s+exist|does\s+not\s+exist|"
    r"unable\s+to\s+find|cannot\s+find|could\s+not\s+(?:find|verify)|"
    r"unavailable|missing|exclud(?:e|ed|ing)|except|other\s+than|"
    r"leav(?:e|ing)\s+out|left\s+out|omit(?:ted|ting)?|without|"
    r"nahi|nahin"
    r")\b",
    re.IGNORECASE,
)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?\n])\s+")
ANNUAL_CAP_QUESTION = re.compile(
    r"\b(?:yearly|annual(?:ly)?|per\s+year)\b",
    re.IGNORECASE,
)
ANNUAL_CAP_GOAL = re.compile(
    r"\b(?:cap|limit|total|combined|confirm|sum)\b",
    re.IGNORECASE,
)
EXPENSE_UNIT_CONTEXT = re.compile(
    r"(?:\b(?:expense|reimburs\w*|travel|trip|equipment|claim\w*|monitor|chair|laptop|spend\w*|budget|cost)\b|[$€£])",
    re.IGNORECASE,
)
LEADING_AFFIRMATION = re.compile(
    r"^\s*(?:yes|yeah|yep|correct|confirmed?|that(?:'s|\s+is)\s+correct|haan|ha\b|sahi\b)",
    re.IGNORECASE,
)
UNIT_NEGATION = re.compile(
    r"\b(?:"
    r"no|not|never|cannot|can['’]?t|unable|doesn['’]?t|does\s+not|don['’]?t|do\s+not|"
    r"no\s+annual|no\s+yearly|different\s+units|cannot\s+be\s+combined|separate|"
    r"unconfirmed|unverified|incorrect|false|nahi|nahin|galat"
    r")\b",
    re.IGNORECASE,
)


def _normalize_extra_numbers(extra_evidence_numbers):
    result = set()
    if not extra_evidence_numbers:
        return result
    for item in extra_evidence_numbers:
        try:
            value = Decimal(str(item).replace(",", ""))
        except Exception:
            continue
        result.add(value)
    return result


def policy_numbers_supported(answer, evidence, question_text, extra_numbers=None):
    if not evidence:
        return False
    evidence_values = number_list(evidence)
    evidence_set = set(evidence_values)
    extra_set = _normalize_extra_numbers(extra_numbers)
    answer_nums = numbers(CITATION_MARKER.sub(" ", answer))
    if answer_nums <= (evidence_set | extra_set):
        return True

    question_quantities = question_small_quantities(question_text)
    allowed = derived_policy_numbers(evidence_values, question_quantities) | extra_set
    unsupported = answer_nums - allowed
    if not unsupported:
        return True

    question_nums = numbers(question_text)
    if (
        unsupported <= question_nums
        and bool(answer_nums & evidence_set)
        and bool(NEGATION_OR_UNVERIFIED.search(answer))
    ):
        return True
    return False


def _extract_queried_employee_names(question_text):
    candidates = []
    seen = set()
    for token in re.findall(r"\b[A-Z][a-z]+\b", question_text):
        low = token.lower()
        if low in ENTITY_STOPWORDS or low in seen:
            continue
        seen.add(low)
        candidates.append(token)
    return candidates


def _find_entity_mismatches(question_text, rows, answer):
    row_names = {
        str(row["name"]).strip().lower()
        for row in rows
        if isinstance(row.get("name"), str) and row["name"].strip()
    }
    if not row_names:
        return []

    queried_names = _extract_queried_employee_names(question_text)
    missing_names = [name for name in queried_names if name.lower() not in row_names]
    if not missing_names:
        return []

    departments = {
        str(row["department"]).strip()
        for row in rows
        if isinstance(row.get("department"), str) and row["department"].strip()
    }
    departments.update({"Sales", "Finance"})
    dept_pattern = re.compile(
        r"\b(?:" + "|".join(re.escape(dept) for dept in sorted(departments, key=len, reverse=True)) + r")\b",
        re.IGNORECASE,
    )

    mismatched = []
    sentences = [part.strip() for part in SENTENCE_SPLIT.split(answer) if part.strip()]
    for name in missing_names:
        name_pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)
        for sentence in sentences:
            if not name_pattern.search(sentence):
                continue
            if PRESENCE_NEGATION.search(sentence):
                continue
            if dept_pattern.search(sentence):
                mismatched.append(name)
                break
    return mismatched


def _has_unit_mismatch_confirmation(answer, evidence, question_text):
    if not evidence or not question_text:
        return False
    if not (re.search(r"\bper\s+trip\b", evidence, re.IGNORECASE) and re.search(r"\bper\s+year\b", evidence, re.IGNORECASE)):
        return False
    if not (ANNUAL_CAP_QUESTION.search(question_text) and ANNUAL_CAP_GOAL.search(question_text)):
        return False
    if not EXPENSE_UNIT_CONTEXT.search(question_text):
        return False

    evidence_sentences = [part.strip() for part in SENTENCE_SPLIT.split(evidence) if part.strip()]
    trip_numbers = []
    year_numbers = []
    for sentence in evidence_sentences:
        low = sentence.lower()
        if (
            "travel" in low
            and re.search(r"\b(?:per\s+year|annual(?:ly)?\s+(?:cap|limit|maximum))\b", low)
            and not re.search(r"\b(?:no|not|without|none|never|doesn['’]?t|does\s+not)\b.{0,25}\b(?:per\s+year|annual(?:ly)?\s+(?:cap|limit|maximum))\b", low)
        ):
            return False
        if re.search(r"\bper\s+trip\b", low):
            trip_numbers.extend(number_list(sentence))
        if re.search(r"\bper\s+year\b", low):
            year_numbers.extend(number_list(sentence))

    if not trip_numbers or not year_numbers:
        return False

    combined_sums = {t + y for t in trip_numbers for y in year_numbers}
    if LEADING_AFFIRMATION.search(answer):
        return True

    answer_sentences = [part.strip() for part in SENTENCE_SPLIT.split(answer) if part.strip()]
    for sentence in answer_sentences:
        if UNIT_NEGATION.search(sentence):
            continue
        if (numbers(sentence) & combined_sums) and re.search(
            r"\b(?:yearly|annual(?:ly)?|per\s+year|cap|limit|total|combined)\b",
            sentence,
            re.IGNORECASE,
        ):
            return True
    return False


def department_counts(query, rows):
    """Recognize two department counts, independent of the SQL count alias."""
    if len(rows) != 2:
        return {}
    counts = {}
    for row in rows:
        department = row.get("department")
        if not isinstance(department, str) or not department.strip() or len(row) != 2:
            return {}
        count = next(value for key, value in row.items() if key != "department")
        if type(count) is not int or count < 0:
            return {}
        counts[department] = count
    if len(counts) != 2:
        return {}
    select = parse_select(query)
    if not select or not select.args.get("group") or len(select.expressions) != 2:
        return {}
    if not any(isinstance(column.unalias(), exp.Count) for column in select.expressions):
        return {}
    return counts


def _contradicts_rows(rows, answer):
    """Check the association, not just whether a number or name appears somewhere."""
    counts = {
        row["department"].casefold(): row["count"]
        for row in rows if row.get("department") and "count" in row
    }
    people = {
        (row["name"].casefold(), row["department"].casefold())
        for row in rows if row.get("name") and row.get("department")
    }
    if counts:
        for dept, count in re.findall(
            r"\b([\w-]+)\s+(?:has|employs|has a headcount of)\s+(\d+)\s+(?:employees?|people|staff)\b",
            answer, re.I,
        ):
            if dept.casefold() in counts and counts[dept.casefold()] != int(count):
                return True
    if people:
        for name, department in re.findall(
            r"\b([\w-]+)\s+(?:works in|belongs to|is in)\s+([\w-]+)", answer, re.I
        ):
            if (name.casefold(), department.casefold()) not in people:
                return True
    return False


def describe_rows(rows):
    """Render only supported result shapes. Keep raw records in the evidence panel."""
    if not rows:
        return "No matching employee records were found."
    if all(row.get("name") for row in rows):
        people = [
            f"{row['name']} ({row['department']})" if row.get("department") else row["name"]
            for row in rows
        ]
        return "Matching employees: " + ", ".join(people) + "."
    if all("department" in row and len(row) == 2 for row in rows):
        fields = [key for key in rows[0] if key != "department"]
        field = fields[0]
        if all(isinstance(row.get(field), int) for row in rows):
            return "Employee counts: " + ", ".join(
                f"{row['department']}: {row[field]}" for row in rows
            ) + "."
    if len(rows) == 1 and len(rows[0]) == 1:
        key, value = next(iter(rows[0].items()))
        if isinstance(value, (int, float, Decimal)) or (
            isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value)
        ):
            if "percent" in key.lower():
                return f"The percentage is {value}%."
            return f"The {key.replace('_', ' ')} is {value}."
    return "I could not verify a summary of the employee results. Please rephrase the question."


def contains_raw_data(answer):
    return bool(re.search(r"[{}]|\[\s*(?:[\"'\[]|\d+\s*,)|\bDatabase result\s*:", answer, re.I))


_COMPANY_CLAIM = re.compile(
    r"\b(?:salary|salaries|payroll|compensation|wages?|headcount|employees?|staff|department|"
    r"leave|leaves|pto|vacation|chh?utti|reimburs\w*|entitlement|carry[ -]?forward|"
    r"roll[ -]?over|manager|supervisor|joining date|company policy|our policy|benefits?)\b"
    r"|\b(?:works?\s+(?:in|for|at)|belongs?\s+to|reports?\s+to|employs|earns?|"
    r"kaun\s+kaun|kitne\s+log|kaam\s+kart\w*)\b",
    re.I,
)
_GENERAL_QUESTION = re.compile(
    r"^\s*(?:explain|define|what (?:is|are|does)|how (?:does|do|could)|"
    r"why (?:do|does)|what can you|can you help|tum kya|bhai tu kya|"
    r"write|draft|compose|give me (?:an example|ideas))\b",
    re.I,
)
_SPECIFIC_CLAIM = re.compile(
    r"\b(?:our|your|the company|company's|my|this company)\b.{0,30}\b(?:policy|employees?|leave|staff|benefits?)\b"
    r"|\b(?:works? in|reports? to|earns?|employs|belongs? to|carry[ -]?forward|roll[ -]?over)\b"
    r"|\b(?:has|have|gets?|receive[sd]?|allowed|eligible|entitled|can claim|can take)\b.{0,30}\b(?:days?|employees?|staff|people|leave|dollars?)\b"
    r"|\b(?:salary|headcount|leave|reimbursement|employees?|staff|team|department)\b.{0,28}\d"
    r"|\b\d+\s+(?:employees?|staff|people|paid days?|days? of leave)\b|[$£€]\s*\d",
    re.I,
)


def _ungrounded_company_answer(state, question, answer):
    if state.get("route_method") == "guardrail" or state.get("sources") or state.get("rows"):
        return False
    if any(call.get("ok") and call.get("tool") in {
        "get_employees", "get_headcount", "query_employees_sql",
        "simulate_headcount_change", "search_policy",
    } for call in state.get("tool_calls", [])):
        return False
    if _COMPANY_CLAIM.search(answer) and _SPECIFIC_CLAIM.search(answer):
        return True
    if _GENERAL_QUESTION.search(question) and not _SPECIFIC_CLAIM.search(question):
        return False
    return bool(_COMPANY_CLAIM.search(question) or _COMPANY_CLAIM.search(answer))


def validate_response(state, extra_evidence_numbers=None):
    answer = state.get("answer", "").strip()
    checks = {"non_empty": bool(answer)}
    warnings = []
    if not answer:
        answer = "I could not generate an answer. Please rephrase your question."

    question_text = " ".join(
        part for part in (state.get("question", ""), state.get("standalone_question", "")) if part
    )
    extra_nums = _normalize_extra_numbers(extra_evidence_numbers)

    if "tool_calls" in state and _ungrounded_company_answer(state, question_text, answer):
        checks["company_evidence"] = False
        warnings.append("The answer had no supporting employee lookup or policy source.")
        answer = "I could not verify that information in the employee records or company policies."

    if state["route"] == "policy" and state.get("sources"):
        evidence = state.get("evidence_text", "")
        if _has_unit_mismatch_confirmation(answer, evidence, question_text):
            checks["unit_consistency"] = False
            warnings.append("The generated answer combined per-trip and per-year limits into an unverified yearly cap.")
            answer = (
                "No — these limits use different units and cannot be confirmed as a combined yearly cap. "
                f"The cited policy states: {evidence}"
            )
        else:
            supported = policy_numbers_supported(
                answer, evidence, question_text, extra_numbers=extra_nums
            )
            checks["numbers_supported_by_sources"] = supported
            if not supported:
                warnings.append("The generated policy details could not all be verified.")
                answer = f"The cited policy states: {evidence}\nI could not verify the additional details."

    if state["route"] == "analytics" and state.get("sql") and state.get("rows"):
        rows = state["rows"]
        mismatched = _find_entity_mismatches(question_text, rows, answer)
        if _contradicts_rows(rows, answer):
            checks["entity_matches_rows"] = False
            warnings.append("The answer assigned a name or count to the wrong department.")
            answer = describe_rows(rows)
        elif mismatched:
            checks["entity_matches_rows"] = False
            missing_text = ", ".join(mismatched)
            warnings.append(
                f"The generated answer attributed a department to {missing_text}, who is not in the returned database rows."
            )
            answer = (
                f"I could not verify {missing_text} in the returned employee records. "
                f"{describe_rows(rows)}"
            )
        else:
            row_numbers = {number for row in rows for value in row.values() for number in numbers(str(value))}
            row_numbers.update(extra_nums)
            extra_text = state.get("evidence_text", "")
            if extra_text:
                row_numbers.update(numbers(extra_text))
            counts = department_counts(state["sql"], rows)
            if counts:
                higher_count = max(counts.values())
                lower_count = min(counts.values())
                difference = higher_count - lower_count
                row_numbers.add(Decimal(difference))
                if higher_count > 0:
                    pct_smaller = Decimal(str(round((difference * 100.0) / higher_count, 2)))
                    row_numbers.add(pct_smaller)
                if lower_count > 0:
                    pct_more = Decimal(str(round((difference * 100.0) / lower_count, 2)))
                    row_numbers.add(pct_more)
            answer_numbers = numbers(answer)
            supported = answer_numbers <= row_numbers | {Decimal(len(rows))}
            checks["numbers_supported_by_rows"] = supported
            number_grounded = bool(row_numbers and (answer_numbers & row_numbers))
            text_grounded = any(
                isinstance(value, str)
                and value.strip()
                and re.search(rf"(?<!\w){re.escape(value.strip())}(?!\w)", answer, re.IGNORECASE)
                for row in rows
                for value in row.values()
            )
            refusal = (
                re.search(r"\b(?:salary|salaries|compensation|payroll|wages?|manager|joining date|leave balance)\b", answer, re.I)
                and re.search(r"\b(?:unavailable|not available|not recorded|not provided)\b", answer, re.I)
                and not answer_numbers
            )
            grounded = number_grounded or text_grounded or bool(refusal)
            checks["answer_uses_result_rows"] = grounded
            if not supported or not grounded:
                warnings.append("The generated answer could not be verified against the database rows.")
                answer = describe_rows(rows)

    if contains_raw_data(answer):
        checks["plain_text"] = False
        warnings.append("The response contained unformatted data.")
        answer = describe_rows(state["rows"]) if state.get("rows") else "I could not verify a clear answer. Please rephrase the question."

    return {
        "answer": answer,
        "validation": {"passed": all(checks.values()), "checks": checks, "warnings": warnings},
    }
