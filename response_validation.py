import json
import re
from decimal import Decimal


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


def policy_numbers_supported(answer, evidence, question_text):
    if not evidence:
        return False
    evidence_values = number_list(evidence)
    evidence_set = set(evidence_values)
    answer_nums = numbers(CITATION_MARKER.sub(" ", answer))
    if answer_nums <= evidence_set:
        return True

    question_quantities = question_small_quantities(question_text)
    allowed = derived_policy_numbers(evidence_values, question_quantities)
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


def validate_response(state):
    answer = state.get("answer", "").strip()
    checks = {"non_empty": bool(answer)}
    warnings = []
    if not answer:
        answer = "I could not generate an answer. Please rephrase your question."

    if state["route"] == "policy" and state.get("sources"):
        evidence = state.get("evidence_text", "")
        question_text = " ".join(
            part for part in (state.get("question", ""), state.get("standalone_question", "")) if part
        )
        supported = policy_numbers_supported(answer, evidence, question_text)
        checks["numbers_supported_by_sources"] = supported
        if not supported:
            warnings.append("The generated policy details could not all be verified.")
            answer = f"The cited policy states: {evidence}\nI could not verify the additional details."

    if state["route"] == "analytics" and state.get("sql") and state.get("rows"):
        rows = state["rows"]
        evidence = json.dumps(rows, default=str)
        row_numbers = numbers(evidence)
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
        grounded = number_grounded or text_grounded
        checks["answer_uses_result_rows"] = grounded
        if not supported or not grounded:
            warnings.append("The generated answer could not be verified against the database rows.")
            answer = "Database result: " + evidence

    return {
        "answer": answer,
        "validation": {"passed": all(checks.values()), "checks": checks, "warnings": warnings},
    }
