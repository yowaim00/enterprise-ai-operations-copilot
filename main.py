import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.security import HTTPAuthorizationCredentials
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, ValidationError

from access import TOKEN_LIFETIME, Login, Principal, bearer, current_user, login_user
import audit_store
from copilot import Citation, Route, chat_graph
from database import count_employees
from db_pool import close_pool, get_connection
import document_service
from health import health
from metrics import (
    AGENT_ROUTE,
    CACHE_HITS,
    CACHE_MISSES,
    CHAT_LATENCY as chat_latency,
    CHAT_REQUESTS as chat_requests,
    DOCUMENTS_INGESTED as documents_ingested,
    GUARDRAIL_BLOCKS,
    HTTP_ERRORS,
    HTTP_IN_FLIGHT,
    HTTP_LATENCY,
    HTTP_REQUESTS,
    RATE_LIMITED_REQUESTS as rate_limited_requests,
)
from session_store import (
    CACHE_TTL,
    DEFAULT_RATE_LIMIT_PER_MINUTE,
    SESSION_TTL,
    SessionStore,
    cache_key,
    memory_key,
)
from telemetry import tracer

ANALYTICS_TOOL_NAMES = frozenset({
    "get_employees",
    "get_headcount",
    "simulate_headcount_change",
    "query_employees_sql",
})


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        yield
    finally:
        close_pool()


def _rate_limit_per_minute() -> int:
    raw = os.getenv("RATE_LIMIT_PER_MINUTE", "").strip()
    if not raw:
        return DEFAULT_RATE_LIMIT_PER_MINUTE
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_RATE_LIMIT_PER_MINUTE


app = FastAPI(title="Enterprise AI Operations Copilot", version="1.0.0", lifespan=lifespan)
logger = logging.getLogger("uvicorn.error")
CurrentUser = Annotated[Principal, Depends(current_user)]


@app.middleware("http")
async def record_http_metrics(request: Request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)
    started = time.perf_counter()
    HTTP_IN_FLIGHT.inc()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        path_label = getattr(route, "path", None) or "unmatched"
        elapsed = time.perf_counter() - started
        HTTP_IN_FLIGHT.dec()
        HTTP_REQUESTS.labels(method=request.method, path=path_label, status=str(status_code)).inc()
        HTTP_LATENCY.labels(method=request.method, path=path_label).observe(elapsed)
        if status_code >= 500:
            HTTP_ERRORS.labels(path=path_label).inc()


def require_admin(user: CurrentUser) -> Principal:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="This endpoint requires an admin.")
    return user


AdminUser = Annotated[Principal, Depends(require_admin)]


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
        with get_connection(connect_timeout=3) as connection:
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
def chat(body: ChatRequest, user: CurrentUser, response: Response) -> ChatResponse:
    started = time.monotonic()
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Type a question.")

    session_id = body.session_id or uuid4()
    store = SessionStore()
    limit = _rate_limit_per_minute()
    allowed, remaining, reset_seconds = store.check_rate_limit(user.username, limit)
    if not allowed:
        rate_limited_requests.inc()
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please try again shortly.",
            headers={
                "Retry-After": str(reset_seconds),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
            },
        )
    if limit > 0:
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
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
    if body.session_id is None:
        (CACHE_HITS if cached else CACHE_MISSES).inc()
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
    duration_ms = round(elapsed * 1000)
    audit_store.record_turn(
        session_id=session_id,
        username=user.username,
        question=question,
        answer=answer.answer,
        route=answer.route,
        route_method=answer.route_method,
        cached=cached,
        latency_ms=duration_ms,
    )
    chat_latency.observe(elapsed)
    chat_requests.labels(route=answer.route, cached=str(cached).lower()).inc()
    AGENT_ROUTE.labels(route=answer.route, method=answer.route_method).inc()
    if answer.route_method == "guardrail":
        GUARDRAIL_BLOCKS.labels(guardrail="route", reason="blocked").inc()
    if not answer.validation.get("passed", True):
        GUARDRAIL_BLOCKS.labels(guardrail="response", reason="validation_failed").inc()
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
        "duration_ms": duration_ms,
        "trace_id": f"{context.trace_id:032x}" if context.is_valid else None,
    }))
    return ChatResponse(**answer.model_dump(), session_id=session_id, cached=cached)


@app.get("/chat/{session_id}/history")
def chat_history(session_id: UUID, user: CurrentUser):
    return {"session_id": session_id, "messages": SessionStore().history(user.username, session_id)}


@app.delete("/chat/{session_id}", status_code=204)
def clear_chat_session(session_id: UUID, user: CurrentUser) -> Response:
    SessionStore().clear_session(user.username, session_id)
    return Response(status_code=204)


@app.post("/documents", status_code=201)
async def upload_document(
    user: AdminUser,
    file: UploadFile = File(...),
    force: bool = False,
):
    data = await file.read(document_service.MAX_UPLOAD_BYTES + 1)
    try:
        result = document_service.ingest_document_bytes(
            file.filename or "upload",
            data,
            user.username,
            force=force,
        )
    except document_service.DocumentManagementDisabled as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="The policy store is unavailable.") from error

    if result["status"] == "ingested":
        documents_ingested.inc()
        SessionStore().invalidate_answer_cache()
    return result


@app.get("/documents")
def list_documents(_user: CurrentUser):
    try:
        return document_service.list_documents()
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="The policy store is unavailable.") from error


@app.delete("/documents/{filename}", status_code=204)
def remove_document(filename: str, _user: AdminUser) -> Response:
    try:
        deleted = document_service.delete_document(filename)
    except document_service.DocumentManagementDisabled as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="The policy store is unavailable.") from error
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found.")
    SessionStore().invalidate_answer_cache()
    return Response(status_code=204)


@app.get("/admin/status")
def admin_status(user: AdminUser):
    return {"status": "ok", "role": user.role}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
