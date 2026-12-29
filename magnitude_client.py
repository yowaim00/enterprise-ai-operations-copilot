import json
import os
import time

import httpx2

from metrics import LLM_LATENCY, LLM_REQUESTS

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
    """The configured LLM could not provide a reply."""


class ModelTimeoutError(ModelReplyError):
    """The configured LLM request timed out."""


class ModelJSONError(ModelReplyError):
    """The configured LLM returned invalid, truncated, or malformed JSON."""


def _llm_chat_url() -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    if base_url:
        normalized = base_url.rstrip("/")
        if not normalized.endswith("/chat/completions"):
            normalized = f"{normalized}/chat/completions"
        return normalized
    return os.getenv("MAGNITUDE_CHAT_URL") or CHAT_URL


def _llm_model() -> str:
    return (
        os.getenv("LLM_MODEL")
        or os.getenv("MAGNITUDE_MODEL")
        or MODEL_ID
    )


def _llm_timeout() -> float:
    raw = os.getenv("LLM_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return 60.0
    try:
        value = float(raw)
        return value if value > 0 else 60.0
    except ValueError:
        return 60.0


def _llm_headers() -> dict[str, str]:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if api_key:
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def _post_chat_completion(
    messages: list[dict],
    schema: dict,
    schema_name: str,
    max_tokens: int,
) -> tuple[str, str | None]:
    payload = {
        "model": _llm_model(),
        "messages": messages,
        "stream": False,
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema,
            },
        },
    }
    reasoning_effort = os.getenv("LLM_REASONING_EFFORT", "none").strip()
    if reasoning_effort and reasoning_effort.lower() != "omit":
        payload["reasoning_effort"] = reasoning_effort

    started = time.perf_counter()
    status_label = "error"
    try:
        try:
            response = httpx2.post(
                _llm_chat_url(),
                json=payload,
                headers=_llm_headers(),
                timeout=_llm_timeout(),
            )
            response.raise_for_status()
        except httpx2.TimeoutException:
            status_label = "timeout"
            raise ModelTimeoutError("The language model request timed out.") from None
        except httpx2.HTTPStatusError as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            detail = f" (HTTP {status})" if isinstance(status, int) else ""
            raise ModelReplyError(f"The language model request failed{detail}.") from None
        except httpx2.HTTPError:
            raise ModelReplyError("The language model did not return a usable reply.") from None

        try:
            body = response.json()
            choice = body["choices"][0]
            finish_reason = choice.get("finish_reason")
            reply = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelJSONError("The language model returned an invalid response payload.") from None

        if not isinstance(reply, str):
            raise ModelJSONError("The language model did not return a text reply.")
        status_label = "ok"
        return reply, finish_reason if isinstance(finish_reason, str) else None
    finally:
        LLM_REQUESTS.labels(task=schema_name, status=status_label).inc()
        LLM_LATENCY.labels(task=schema_name).observe(time.perf_counter() - started)


def request_structured_reply(
    question: str, instructions: str, schema: dict, schema_name: str,
    max_tokens: int = 60
) -> str:
    messages = [
        {"role": "system", "content": instructions},
        {"role": "user", "content": question},
    ]
    reply, _ = _post_chat_completion(messages, schema, schema_name, max_tokens)
    return reply


def request_structured_json(
    messages: list[dict],
    instructions: str,
    schema: dict,
    schema_name: str,
    max_tokens: int = 600,
    retry_on_json_error: bool = True,
) -> dict:
    full_messages = list(messages)
    if instructions:
        full_messages = [{"role": "system", "content": instructions}, *full_messages]

    attempts = [max_tokens]
    if retry_on_json_error:
        attempts.append(max(max_tokens + 200, 800))

    last_error = "The language model returned invalid JSON."
    for attempt_index, token_limit in enumerate(attempts):
        reply, finish_reason = _post_chat_completion(
            full_messages, schema, schema_name, token_limit
        )
        truncated = finish_reason == "length"
        try:
            parsed = json.loads(reply)
        except json.JSONDecodeError:
            last_error = (
                "The language model response was truncated before completing JSON."
                if truncated
                else "The language model returned invalid JSON."
            )
            if attempt_index + 1 < len(attempts):
                continue
            raise ModelJSONError(last_error) from None

        if not isinstance(parsed, dict):
            last_error = "The language model returned JSON of an unexpected type."
            if attempt_index + 1 < len(attempts):
                continue
            raise ModelJSONError(last_error)

        if truncated and attempt_index + 1 < len(attempts):
            last_error = "The language model response was truncated."
            continue

        return parsed

    raise ModelJSONError(last_error)


def request_agent_step(
    messages: list[dict],
    tool_descriptions,
    max_tokens: int = 600,
) -> dict:
    tool_names: list[str] = []
    if isinstance(tool_descriptions, str):
        tools_text = tool_descriptions
    else:
        if isinstance(tool_descriptions, (list, tuple)):
            for item in tool_descriptions:
                if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                    tool_names.append(item["name"].strip())
        tools_text = json.dumps(tool_descriptions, ensure_ascii=False)

    instructions = (
        "You are an Enterprise AI Operations Copilot agent. Answer English and Hinglish questions accurately.\n"
        "Use the provided tools and call multiple tools across steps whenever needed (for example, combine employee lookup, policy search, or calculation).\n"
        "Rules:\n"
        "- Choose action=\"call_tool\" with tool, arguments object, and top-level short reason, OR action=\"final\" with a concise answer in English.\n"
        "- Put ONLY documented tool parameters inside arguments; never include \"reason\", null, or empty optional keys inside arguments.\n"
        "- Always write the final answer in plain English, even for Hindi or Hinglish questions. Use English words and Latin letters.\n"
        "- For capability questions (\"what can you do\", \"kya kar sakte ho\"), call get_capabilities. For Hinglish employee lookups (\"Finance me kaun kaun hai?\", \"Sales mein kaun?\"), call get_employees. For hypotheticals (\"if one moves\", \"agar 2 log aur\"), call simulate_headcount_change with move OR add (not both).\n"
        "- Ground every employee fact, policy rule, citation, percentage, and total strictly in tool outputs.\n"
        "- Employee records store only id, name, and department. Never invent salary, join date, manager, leave usage, claim history, or unstated policy rules.\n"
        "- Never treat hypothetical scenarios as database modifications or claim records were changed.\n"
        "- Keep policy units distinct (for example, per_trip vs per_year); never combine them into an unstated annual cap.\n"
        "- Never dump raw JSON in the final answer.\n"
        f"Available tools:\n{tools_text}"
    )

    call_branches: list[dict] = []
    if isinstance(tool_descriptions, (list, tuple)):
        seen_names: set[str] = set()
        for item in tool_descriptions:
            if (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and item["name"].strip()
                and isinstance(item.get("parameters"), dict)
            ):
                name = item["name"].strip()
                if name in seen_names:
                    continue
                seen_names.add(name)
                call_branches.append({
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["call_tool"]},
                        "tool": {"type": "string", "enum": [name]},
                        "arguments": item["parameters"],
                        "reason": {"type": "string"},
                    },
                    "required": ["action", "tool", "arguments", "reason"],
                    "additionalProperties": False,
                })

    if not call_branches:
        tool_name_schema: dict = {"type": "string"}
        if tool_names:
            tool_name_schema["enum"] = list(dict.fromkeys(tool_names))
        call_branches.append({
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["call_tool"]},
                "tool": tool_name_schema,
                "arguments": {"type": "object"},
                "reason": {"type": "string"},
            },
            "required": ["action", "tool", "arguments", "reason"],
            "additionalProperties": False,
        })

    schema = {
        "anyOf": [
            *call_branches,
            {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["final"]},
                    "answer": {"type": "string"},
                },
                "required": ["action", "answer"],
                "additionalProperties": False,
            },
        ]
    }

    parsed = request_structured_json(
        messages=messages,
        instructions=instructions,
        schema=schema,
        schema_name="agent_step",
        max_tokens=max_tokens,
        retry_on_json_error=True,
    )
    action = parsed.get("action")
    if action == "call_tool":
        if (
            not isinstance(parsed.get("tool"), str)
            or not parsed["tool"].strip()
            or not isinstance(parsed.get("arguments"), dict)
        ):
            raise ModelJSONError("The agent returned a malformed tool call.")
        if tool_names and parsed["tool"] not in tool_names:
            raise ModelJSONError("The agent selected an unknown tool.")
        return {
            "action": "call_tool",
            "tool": parsed["tool"].strip(),
            "arguments": parsed["arguments"],
            "reason": parsed.get("reason") if isinstance(parsed.get("reason"), str) else "",
        }
    if action == "final":
        answer = parsed.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            raise ModelJSONError("The agent returned an empty final answer.")
        return {"action": "final", "answer": answer.strip()}
    raise ModelJSONError("The agent returned an unsupported action.")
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
Write the answer in English, regardless of the question's language.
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
        "policy_answer", max_tokens=600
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
    Write the answer in English, regardless of the question's language.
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
Always answer in English in one to three concise sentences, even for Hindi or Hinglish questions.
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



def request_sql_answer(question, rows):
    instructions = """
    Write the answer in English, regardless of the question's language.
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
Always answer in English in one to three concise sentences, even for Hindi or Hinglish questions.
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