import hashlib
import math
import os
import re

import psycopg

from db_pool import get_connection
from metrics import RAG_REQUESTS, RAG_TOP_SCORE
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

    with get_connection(connect_timeout=5) as connection:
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


def policy_distance_threshold():
    """Maximum cosine distance. Smaller values require a closer match."""
    threshold = float(os.getenv("POLICY_DISTANCE_THRESHOLD", "0.40"))
    if not 0 <= threshold <= 2:
        raise ValueError("POLICY_DISTANCE_THRESHOLD must be between 0 and 2.")
    return threshold


def _semantic_query(question):
    # Expand local wording for retrieval only. The answer still uses the original question.
    text = re.sub(r"\b(?:b[iy]m[aá]r[i]?|beemar[i]?)\b", "sick", question, flags=re.I)
    text = re.sub(r"\bchh?utti(?:yan)?\b", "leave", text, flags=re.I)
    text = re.sub(r"\bkitn[iea]\b", "how many", text, flags=re.I)
    text = re.sub(r"\b(?:milti|milta|milte)\s+ha(?:i|in)\b", "are available", text, flags=re.I)
    return text


def retrieve_semantic_sections(question, connection, top_k=2):
    from embeddings import embed_query

    threshold = policy_distance_threshold()
    # A nearby vector cannot establish coverage of a different benefit or a caregiver.
    if re.search(r"\b(?:remote work|work from home|parking|caregiver|family leave|parental leave)\b", question, re.I):
        RAG_REQUESTS.labels(outcome="topic_excluded").inc()
        return []
    if re.search(r"\b(?:parent|father|mother|dad|mom|papa|mummy|family member)\b", question, re.I) and re.search(
        r"\b(?:sick|ill|hospital|care|leave|chh?utti)\b", question, re.I
    ):
        RAG_REQUESTS.labels(outcome="topic_excluded").inc()
        return []
    vector = embed_query(_semantic_query(question))

    rows = connection.execute(
        """
        SELECT document, section, body, page,
        semantic_embedding <=> %s::vector AS distance
        FROM public.policy_sections
        WHERE semantic_embedding IS NOT NULL
        ORDER BY distance
        LIMIT %s
        """,
        (str(vector), top_k),
    ).fetchall()

    if rows and isinstance(rows[0][4], (int, float)):
        similarity = max(0.0, min(1.0, 1.0 - float(rows[0][4])))
        RAG_TOP_SCORE.observe(similarity)

    filtered = [row for row in rows if row[4] is not None and row[4] <= threshold]
    RAG_REQUESTS.labels(outcome="answered" if filtered else "no_context").inc()
    return filtered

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
