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
    question: str, instructions: str, schema: dict, schema_name: str
) -> str:
    payload = {
        "model": os.getenv("MAGNITUDE_MODEL", MODEL_ID),
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": question},
        ],
        "stream": False,
        "temperature": 0,
        "max_tokens": 60,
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
    instructions = """Classify the user question into one route.
    policy: company policies, leave, benefits, allowances or reimbursement.
    analytics: questions about employee counts or reporting figures, including team size.
    general: greetings, requests to change records, or unrelated questions.
    Examples:
    Finance team size? -> analytics
    How many people work in Sales? -> analytics
    Sales leave? -> policy
    What is the daily meal allowance? -> policy
    Hello -> general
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
