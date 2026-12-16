import hashlib
import math
import re

import psycopg

from read_policy import PolicySection
from telemetry import tracer

VECTOR_SIZE = 128
POLICY_ALIASES = {
    "vacation": ("annual", "leave"),
    "holiday": ("annual", "leave"),
    "holidays": ("annual", "leave"),
    "pto": ("annual", "leave"),
    "chutti": ("leave",),
    "chhutti": ("leave",),
    "illness": ("sick", "leave"),
    "sickness": ("sick", "leave"),
    "reimburse": ("reimbursement",),
    "reimbursed": ("reimbursement",),
}
IGNORED_WORDS = set(
    "a an the is are do does how many much what my me i can get for of per to "
    "kitni kitne kya hai hain milti milta paid days day year employees employee "
    "full time policy".split()
)


def policy_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z]+", text.lower())
    terms = set()
    for word in words:
        if word not in IGNORED_WORDS:
            terms.update(POLICY_ALIASES.get(word, (word,)))
    return terms


def encode_terms(terms: set[str]) -> str:
    """Build a small deterministic lexical vector for the synthetic demo."""
    vector = [0.0] * VECTOR_SIZE
    for term in terms:
        index = int.from_bytes(hashlib.blake2s(term.encode(), digest_size=4).digest()) % VECTOR_SIZE
        vector[index] += 1.0
    length = math.sqrt(sum(value * value for value in vector))
    if length:
        vector = [value / length for value in vector]
    return "[" + ",".join(format(value, ".6g") for value in vector) + "]"


def replace_sections(connection, sections: list[PolicySection]) -> None:
    connection.execute("DELETE FROM public.policy_sections")
    for section in sections:
        connection.execute(
            """INSERT INTO public.policy_sections (document, section, body, page, embedding)
               VALUES (%s, %s, %s, %s, %s::vector)""",
            (section.document, section.section, section.text, section.page or 0, encode_terms(policy_terms(section.section))),
        )


@tracer.start_as_current_span("postgres.policy_search")
def find_policy_section(question: str) -> PolicySection | None:
    terms = policy_terms(question)
    if not terms.intersection({"annual", "sick", "travel", "equipment", "reimbursement"}):
        return None

    with psycopg.connect(connect_timeout=5) as connection:
        rows = connection.execute(
            """SELECT document, section, body, page, embedding <=> %s::vector AS distance
               FROM public.policy_sections ORDER BY distance, document, section, page LIMIT 2""",
            (encode_terms(terms),),
        ).fetchall()
    if not rows or rows[0][4] > 0.55:
        return None
    if len(rows) > 1 and abs(rows[1][4] - rows[0][4]) < 0.05:
        return None
    return PolicySection(*rows[0][:3], page=rows[0][3] or None)
