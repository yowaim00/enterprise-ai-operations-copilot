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
    current_keys = {(section.document, section.section, section.page or 0) for section in sections}
    if len(current_keys) != len(sections):
        raise ValueError("Policy sections must have unique document, section and page keys.")

    stored_keys = set(connection.execute(
        "SELECT document, section, page FROM public.policy_sections"
    ).fetchall())
    for key in stored_keys - current_keys:
        connection.execute(
            "DELETE FROM public.policy_sections WHERE document = %s AND section = %s AND page = %s",
            key,
        )

    for section in sections:
        connection.execute(
            """INSERT INTO public.policy_sections (document, section, body, page, embedding)
               VALUES (%s, %s, %s, %s, %s::vector)
               ON CONFLICT (document, section, page) DO UPDATE SET
                   semantic_embedding = CASE
                       WHEN policy_sections.body = EXCLUDED.body THEN policy_sections.semantic_embedding
                       ELSE NULL
                   END,
                   body = EXCLUDED.body,
                   embedding = EXCLUDED.embedding""",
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


def index_semantic_embeddings(connection):
    from embeddings import embed_document

    rows = connection.execute(
        "SELECT document, section, body, page "
        "FROM public.policy_sections WHERE semantic_embedding IS NULL"
    ).fetchall()

    for document, section, body, page in rows:
        vector = embed_document(section + "\n" + body)

        connection.execute(
            """
            UPDATE public.policy_sections
            SET semantic_embedding = %s::vector
            WHERE document = %s AND section = %s AND page = %s
            """,
            (str(vector), document, section, page),
        )


def retrieve_semantic_sections(question, connection):
    from embeddings import embed_query

    vector = embed_query(question)

    rows = connection.execute(
        """
        SELECT document, section, body, page,
        semantic_embedding <=> %s::vector AS distance
        FROM public.policy_sections
        WHERE semantic_embedding IS NOT NULL
        ORDER BY distance
        LIMIT 2
        """,
        (str(vector),),
    ).fetchall()

    return rows

def build_policy_context(rows):
    excerpts = []

    for index, row in enumerate(rows, start=1):
        excerpts.append(
            f"[{index}] {row[1]}\n{row[2]}"
        )

    return "\n\n".join(excerpts)


def _validate_policy_source(entry, rows):
    if not isinstance(entry, dict):
        return None

    source_id = entry.get("source_id")
    quote = entry.get("quote")

    if type(source_id) is not int:
        return None

    if not 1 <= source_id <= len(rows):
        return None

    row = rows[source_id - 1]

    if not isinstance(quote, str) or not quote.strip():
        return None

    if quote not in row[2]:
        prefix = row[1] + "\n"
        if not quote.startswith(prefix) or not quote[len(prefix):].strip() or quote[len(prefix):] not in row[2]:
            return None

    return row


def validate_policy_reply(reply, rows):
    if not isinstance(reply, dict):
        return None

    if "sources" in reply:
        sources = reply.get("sources")
        if not isinstance(sources, list) or not sources:
            return None

        selected_rows = []
        seen_keys = set()
        for entry in sources:
            row = _validate_policy_source(entry, rows)
            if row is None:
                return None
            key = (row[0], row[1], row[3])
            if key not in seen_keys:
                seen_keys.add(key)
                selected_rows.append(row)

        return selected_rows or None

    return _validate_policy_source(reply, rows)


def generate_policy_reply(question, connection):
    import json
    from magnitude_client import request_policy_answer

    rows = retrieve_semantic_sections(question, connection)

    if not rows:
        return None

    context = build_policy_context(rows)
    reply = json.loads(request_policy_answer(question, context))

    validated = validate_policy_reply(reply, rows)

    if validated is None:
        return None

    selected_rows = validated if isinstance(validated, list) else [validated]

    answer = reply.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return None

    return answer.strip(), selected_rows
