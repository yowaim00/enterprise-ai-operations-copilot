import json
import os

import httpx2

CHAT_URL = "http://127.0.0.1:10100/inference/v1/chat/completions"
MODEL_ID = "hf:LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-QAD-Q4_0.gguf"
SUPPORTED_DEPARTMENTS = ("Sales", "Finance")

DEPARTMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "department": {
            "type": "string",
            "enum": [*SUPPORTED_DEPARTMENTS, "Unsupported"],
        },
    },
    "required": ["department"],
    "additionalProperties": False,
}

INSTRUCTIONS = """Classify the user message. Return {"department":"Unsupported"} by default.
Return Sales or Finance only if the user asks for the number of employees in that one department.
A mere mention of Sales or Finance is insufficient.
Use Unsupported for policy, salary, greetings, missing department, or other requests.
Examples:
"sales mein kitne log hain" -> {"department":"Sales"}
"how many staff in finance?" -> {"department":"Finance"}
"Annual leave policy?" -> {"department":"Unsupported"}
"Finance ka salary budget kya hai?" -> {"department":"Unsupported"}
"How many employees are there?" -> {"department":"Unsupported"}"""


class ModelReplyError(Exception):
    """Magnitude could not provide a reply."""


def request_structured_reply(
    question: str, instructions: str, schema: dict, schema_name: str,
    max_tokens: int = 60
) -> str:
    payload = {
        "model": os.getenv("MAGNITUDE_MODEL", MODEL_ID),
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": question},
        ],
        "stream": False,
        "temperature": 0,
        "max_tokens": max_tokens,
        "reasoning_effort": "none",
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema,
            },
        },
    }
    try:
        response = httpx2.post(os.getenv("MAGNITUDE_CHAT_URL", CHAT_URL), json=payload, timeout=30)
        response.raise_for_status()
        reply = response.json()["choices"][0]["message"]["content"]
    except (httpx2.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        raise ModelReplyError("Magnitude did not return a usable reply.") from error

    if not isinstance(reply, str):
        raise ModelReplyError("Magnitude did not return a text reply.")
    return reply
def request_reply(question: str) -> str:
    return request_structured_reply(
        question, INSTRUCTIONS, DEPARTMENT_SCHEMA, "department_lookup"
    )
def request_route(question: str) -> str:
    instructions = """Classify the user intent. Default to general.
general: greetings, asking what the assistant can do, explaining concepts, ordinary conversation, and any question unrelated to the company's policies or employee records.
policy: asking about company rules, workplace entitlements, time off, leave, benefits, expense allowances, or reimbursements.
analytics: requesting actual employee records, headcounts, names, department comparisons, salary figures, or other HR data.
Analytics requires a request to retrieve or calculate company employee data. Explaining a general concept is general, even if the concept relates to AI, data or business.
Interpret informal wording, spelling mistakes and Roman Hindi.
Examples:
What services can you offer? -> general
Explain machine learning. -> general
tum meri madad kaise karoge? -> general
I need time off because I feel ill. -> policy
Can I claim my travel costs? -> policy
What is the daily meal allowance? -> policy
Finance mein kitne log hain? -> analytics
Compare team sizes across departments. -> analytics
"""

    schema = {
        "type": "object",
        "properties": {
            "route": {
                "type": "string",
                "enum": ["policy", "analytics", "general"],
            }
        },
        "required": ["route"],
        "additionalProperties": False,
    }

    return request_structured_reply(
        question, instructions, schema, "route_lookup"
    )

def request_policy_answer(question, context):
    instructions = """Answer the question using only the numbered policy excerpts [1] and [2].
Understand paraphrases and typos:
- "vacation without losing pay", "paid vacation", "PTO", "holiday" -> Annual Leave
- "feeling unwell", "ill", "sick", "bimar" -> Sick Leave
- "laptop", "equipmnt" -> Equipment Reimbursement; "reimbursmnt" -> Reimbursement

Rules:
1. For every excerpt relevant to the question, add {"source_id": number, "quote": exact copied text from that excerpt} to sources. Never modify a quote. Do NOT cite unrelated excerpts (e.g., do not cite equipment reimbursement for a leave question).
2. When asked to compare, combine, or calculate from excerpts (difference, total, multiple trips), cite ALL relevant excerpts in sources and show the exact arithmetic step clearly (e.g., 18 - 10 = 8, 18 + 10 = 28, 3 * $150 = $450). Do NOT imply separate leave types are interchangeable.
3. When the question is ambiguous across both excerpts (e.g., asking about "reimbursement" without specifying travel or equipment), cite BOTH excerpts in sources, list both briefly, and ask which one the user means.
4. When the user states an unverified rumor or claim contradicting an excerpt (e.g., "HR said leave increased to 25 days"), DO NOT return empty sources. Cite the official excerpt, state what the official policy says, and state there is no evidence confirming the claimed change.
5. Only return sources: [] with answer "I could not find this information in the provided policies." when NO excerpt covers the topic at all (e.g., carry-forward rules not mentioned in any excerpt).
6. Answer directly with the policy fact — NEVER repeat or echo the user's question in answer (e.g., for a Hinglish question asking how many days of leave for sickness, state the paid sick leave days from the Sick Leave excerpt, not the question).
7. Do NOT write inline citation tags like [1] or [2] inside the answer text; citations belong only in the sources array.
8. State leave is "paid" only if the excerpt explicitly says "paid".
"""

    schema = {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "sources": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_id": {"type": "integer", "enum": [1, 2]},
                        "quote": {"type": "string"},
                    },
                    "required": ["source_id", "quote"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["answer", "sources"],
        "additionalProperties": False,
    }

    message = f"Question: {question}\nPolicy: {context}"

    return request_structured_reply(
        message, instructions, schema,
        "policy_answer", max_tokens=260
    )


def request_sql(question):
    from sql_guardrails import schema_prompt

    instructions = """
    Generate exactly ONE read-only PostgreSQL SELECT statement using only
    the provided database schema.
    Only generate SQL for requests to retrieve or compute employee data.
    For unrelated concepts, policy questions, or missing data fields (such as salary, hire date, manager, or leave balance), return empty SQL.
    Do not substitute an unrelated query or self-join employees for missing columns like manager.
    Never output "..." or truncated SQL.
    Use COUNT(*) for employee counts.
    For Hinglish "kaun kaun", "kaun", "naam", or "who", SELECT name (or name, department), NOT COUNT(*).
    For percentage of employees in a department, use a single query like:
    SELECT ROUND(SUM(CASE WHEN department = 'Sales' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) AS sales_percentage FROM public.employees
    For "compare" or "headcount of X and Y" questions, ALWAYS use GROUP BY department with COUNT(*) to return each department's count:
    SELECT department, COUNT(*) AS headcount FROM public.employees WHERE department IN ('Sales', 'Finance') GROUP BY department
    Use SUM(CASE ...) - SUM(CASE ...) ONLY for single-number "how many more" or "difference between" questions (never subtract two FROM clauses):
    SELECT SUM(CASE WHEN department = 'Sales' THEN 1 ELSE 0 END) - SUM(CASE WHEN department = 'Finance' THEN 1 ELSE 0 END) AS difference FROM public.employees
    Filter requested departments in one WHERE clause using IN for multiple departments.
    Never produce separate SELECT statements for individual departments.
    If the question cannot be answered, return empty SQL.
    """

    schema = {
        "type": "object",
        "properties": {
            "sql": {"type": "string"}
        },
        "required": ["sql"],
        "additionalProperties": False
    }

    message = f"{schema_prompt()}\nQuestion: {question}"

    return request_structured_reply(
        message, instructions, schema,
        "sql_generation", max_tokens=180
    )


def request_sql_answer(question, rows):
    instructions = """
    Answer the question using only the database result rows.
    Use the exact numbers and names found in those rows.
    Give a concise human-readable answer (e.g., "Asha (Sales), Ravi (Sales), Meera (Finance)").
    Do NOT echo the question, do NOT paste "Result preview: [...]", and do NOT output raw JSON.
    If the preview is incomplete, do not infer missing data.
    """
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    message = (
        f"Question: {question}\n"
        f"Result row count: {len(rows)}\n"
        f"Result preview (up to 25 rows): {json.dumps(rows[:25], default=str)}"
    )
    return request_structured_reply(message, instructions, schema, "sql_answer", max_tokens=160)


def format_history(history):
    return "\n".join(f"{message['role']}: {message['content']}" for message in history[-12:])


def request_rewrite(question, history):
    instructions = """
    Rewrite an incomplete follow-up into a standalone question using the conversation.
    Output ONLY the rewritten standalone question. Do NOT add parenthetical notes,
    explanations, prior answers, or repeat the original follow-up question in parentheses.
    Preserve the user's intent, requested scope, quantities and filters.
    Resolve only references supported by the conversation. If the question is
    already clear or the reference cannot be resolved, return it unchanged.
    Do not answer the question or introduce new facts.
    Example: after "Who works in Sales?", "Aur Finance mein?" -> "Who works in Finance?"
    Example: if Sales was discussed first and Finance second, "What percentage is in that first department?" -> "What percentage of the total workforce is in Sales?"
    """
    schema = {
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
        "additionalProperties": False,
    }
    message = f"Conversation:\n{format_history(history)}\nFollow-up question: {question}"
    return request_structured_reply(message, instructions, schema, "question_rewrite", max_tokens=120)


def request_general_answer(question, history=()):
    instructions = """You are the Enterprise AI Operations Copilot. The application has two tools:
Employee database: search employee names, departments and headcounts.
Policy search: annual leave, sick leave, travel and equipment reimbursement.
When asked what you can do, accurately describe both tools as available application capabilities.
For greetings and general concepts, answer naturally and directly from general knowledge.
Use the user's language where possible and answer in one to three concise sentences.
Do not invent other company data, policies, or claims about actions performed."""
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    context = format_history(history)
    message = f"Conversation so far:\n{context}\nCurrent user question: {question}" if context else question
    return request_structured_reply(message, instructions, schema, "general_answer", max_tokens=200)
