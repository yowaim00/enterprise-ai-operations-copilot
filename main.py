import json
import logging
import os
import time
from typing import Annotated, Any
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field, ValidationError

from access import TOKEN_LIFETIME, Login, Principal, bearer, current_user, login_user
from copilot import Citation, Route, chat_graph
from database import count_employees
from health import health
from session_store import CACHE_TTL, SESSION_TTL, SessionStore, cache_key, memory_key
from telemetry import tracer

ANALYTICS_TOOL_NAMES = frozenset({
    "get_employees",
    "get_headcount",
    "simulate_headcount_change",
    "query_employees_sql",
})

app = FastAPI(title="Enterprise AI Operations Copilot", version="1.0.0")
logger = logging.getLogger("uvicorn.error")
chat_requests = Counter("ops_chat_requests", "Chat requests by route and cache use", ["route", "cached"])
chat_latency = Histogram("ops_chat_seconds", "Chat latency in seconds")
CurrentUser = Annotated[Principal, Depends(current_user)]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    session_id: UUID | None = None


class ChatAnswer(BaseModel):
    answer: str
    route: Route
    route_method: str
    standalone_question: str | None = None
    sources: list[Citation]
    sql: str | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    validation: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(ChatAnswer):
    session_id: UUID
    cached: bool = False


@app.get("/health")
def get_health():
    return health()


@app.get("/headcount")
def get_headcount(
    department: str,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None,
):
    if os.getenv("REQUIRE_HEADCOUNT_AUTH") == "1":
        current_user(credentials)
    try:
        return {"department": department, "count": count_employees(department)}
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="The employee database is unavailable.") from error


@app.get("/ready")
def readiness():
    try:
        with psycopg.connect(connect_timeout=3) as connection:
            available = connection.execute("SELECT EXISTS (SELECT 1 FROM public.policy_sections)").fetchone()[0]
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="The database is unavailable.") from error
    if not available:
        raise HTTPException(status_code=503, detail="The policy index is empty.")
    return {"status": "ready"}


@app.post("/login")
def create_token(login: Login):
    return {"access_token": login_user(login), "token_type": "bearer", "expires_in": int(TOKEN_LIFETIME.total_seconds())}


@app.get("/me")
def identity(user: CurrentUser) -> Principal:
    return user


@app.post("/chat")
@tracer.start_as_current_span("copilot.chat", record_exception=False)
def chat(body: ChatRequest, user: CurrentUser) -> ChatResponse:
    started = time.monotonic()
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Type a question.")

    session_id = body.session_id or uuid4()
    store = SessionStore()
    use_tool_agent = os.getenv("USE_TOOL_AGENT") == "1"
    conversation_key = memory_key(user.username, session_id)
    answer_key = cache_key(user.username, question)
    cached_reply = store.get(answer_key) if body.session_id is None else None
    answer = None
    if cached_reply is not None:
        try:
            answer = ChatAnswer.model_validate_json(cached_reply)
        except ValidationError:
            logger.warning("invalid_cached_chat_reply")

    cached = answer is not None
    if answer is None:
        try:
            if use_tool_agent:
                from agent_loop import tool_agent_graph

                result = tool_agent_graph.invoke({
                    "question": question,
                    "previous_department": store.get(conversation_key),
                    "history": store.history(user.username, session_id),
                    "session_state": store.get_state(user.username, session_id),
                })
            else:
                result = chat_graph.invoke({
                    "question": question,
                    "previous_department": store.get(conversation_key),
                    "history": store.history(user.username, session_id),
                })
        except psycopg.Error as error:
            raise HTTPException(status_code=503, detail="The database is unavailable.") from error
        answer = ChatAnswer.model_validate(result)
        if result.get("department"):
            store.put(conversation_key, result["department"], SESSION_TTL)
        if use_tool_agent:
            updated_state = result.get("updated_session_state")
            if isinstance(updated_state, dict):
                store.put_state(user.username, session_id, updated_state, SESSION_TTL)
            is_single_policy = (
                body.session_id is None
                and answer.route == "policy"
                and answer.route_method != "fallback"
                and bool(answer.sources)
                and not any(t.get("tool") in ANALYTICS_TOOL_NAMES for t in answer.tool_calls)
            )
            if is_single_policy:
                store.put(answer_key, answer.model_dump_json(), CACHE_TTL)
        elif body.session_id is None and answer.route == "policy" and answer.sources:
            store.put(answer_key, answer.model_dump_json(), CACHE_TTL)
    elif use_tool_agent and answer.sources:
        store.put_state(
            user.username,
            session_id,
            {
                "last_policy_sections": [
                    s["section"] for s in answer.sources if isinstance(s, dict) and s.get("section")
                ],
                "last_mode": answer.route,
            },
            SESSION_TTL,
        )

    store.append_turn(user.username, session_id, question, answer.answer)

    elapsed = time.monotonic() - started
    chat_latency.observe(elapsed)
    chat_requests.labels(route=answer.route, cached=str(cached).lower()).inc()
    span = trace.get_current_span()
    span.set_attributes({
        "copilot.route": answer.route,
        "copilot.cached": cached,
        "copilot.route_method": answer.route_method,
        "copilot.tool_count": len(answer.tool_calls),
    })
    context = span.get_span_context()
    logger.info(json.dumps({
        "event": "chat_answered",
        "route": answer.route,
        "cached": cached,
        "duration_ms": round(elapsed * 1000),
        "trace_id": f"{context.trace_id:032x}" if context.is_valid else None,
    }))
    return ChatResponse(**answer.model_dump(), session_id=session_id, cached=cached)


@app.get("/chat/{session_id}/history")
def chat_history(session_id: UUID, user: CurrentUser):
    return {"session_id": session_id, "messages": SessionStore().history(user.username, session_id)}


@app.get("/admin/status")
def admin_status(user: CurrentUser):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="This endpoint requires an admin.")
    return {"status": "ok", "role": user.role}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
