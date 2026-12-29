"""Prometheus metrics exposed at GET /metrics for Ops Copilot observability."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# ---- HTTP (use FastAPI route templates for path labels) ----
HTTP_REQUESTS = Counter(
    "ops_http_requests_total",
    "HTTP requests by method, route template, and status code",
    ["method", "path", "status"],
)
HTTP_LATENCY = Histogram(
    "ops_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
)
HTTP_IN_FLIGHT = Gauge(
    "ops_http_requests_in_flight",
    "HTTP requests currently in progress",
)
HTTP_ERRORS = Counter(
    "ops_http_errors_total",
    "HTTP 5xx responses by route template",
    ["path"],
)

# ---- Existing chat & platform counters (preserved for compatibility) ----
CHAT_REQUESTS = Counter(
    "ops_chat_requests",
    "Chat requests by route and cache use",
    ["route", "cached"],
)
CHAT_LATENCY = Histogram(
    "ops_chat_seconds",
    "Chat latency in seconds",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40, 80),
)
RATE_LIMITED_REQUESTS = Counter(
    "ops_rate_limited_total",
    "Chat requests rejected by rate limiter",
)
DOCUMENTS_INGESTED = Counter(
    "ops_documents_ingested_total",
    "Policy documents ingested",
)

# ---- Agent & Guardrails ----
AGENT_ROUTE = Counter(
    "ops_agent_route_total",
    "Agent routing decisions by route and method",
    ["route", "method"],
)
GUARDRAIL_BLOCKS = Counter(
    "ops_guardrail_blocks_total",
    "Guardrail interventions by layer and reason",
    ["guardrail", "reason"],
)

# ---- LLM ----
LLM_REQUESTS = Counter(
    "ops_llm_requests_total",
    "LLM calls by task and outcome status",
    ["task", "status"],
)
LLM_LATENCY = Histogram(
    "ops_llm_request_duration_seconds",
    "LLM call latency in seconds",
    ["task"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40, 80),
)

# ---- RAG & drift ----
RAG_REQUESTS = Counter(
    "ops_rag_requests_total",
    "Semantic RAG retrieval invocations by outcome",
    ["outcome"],
)
RAG_TOP_SCORE = Histogram(
    "ops_rag_top_score",
    "Best retrieved cosine similarity score (1 - distance)",
    buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
)

# ---- SQL ----
SQL_QUERIES = Counter(
    "ops_sql_queries_total",
    "Validated SQL executions by outcome",
    ["outcome"],
)
SQL_LATENCY = Histogram(
    "ops_sql_query_duration_seconds",
    "SQL execution latency in seconds",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 5),
)

# ---- Cache ----
CACHE_HITS = Counter("ops_cache_hits_total", "Answer cache hits")
CACHE_MISSES = Counter("ops_cache_misses_total", "Answer cache misses")
