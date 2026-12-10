# Architecture

## Business problem

An internal operations assistant should answer questions backed by structured business records and company documents. Start with synthetic department and employee records and policy documents. An analyst should be able to ask for a department headcount or a policy detail and see the evidence used.

## Requirements

- Return reliable figures for supported database questions and cite the source page for policy answers.
- Restrict access at the API and database layers. Run analytics queries in a read-only database context.
- Make behavior testable with a deterministic local model substitute. Add logs and metrics once there is a request path to observe.

## Current design

V0.2 runs FastAPI from `main.py`. The `GET /health` handler calls `health()` from `health.py` and returns its status as JSON. This response shows that the API can respond to a request. Dependency readiness checks make sense once the API has required dependencies.

From the implementation folder in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v
.\.venv\Scripts\python.exe -m uvicorn main:app
```

With the server running, open `http://127.0.0.1:8000/health`. Expect HTTP 200 and `{"status":"healthy"}`.

## Planned request flow

1. FastAPI accepts a validated question and checks the caller's permission.
2. A LangGraph router selects policy retrieval, read-only SQL, or a general answer.
3. The selected path returns an answer and evidence. The API serializes the result for the client.

PostgreSQL will store records, and pgvector will support document retrieval. Redis will be introduced when conversation state or response caching needs it. Local development will start with one service at a time. Streamlit can consume the same API once the backend is working.

## Reference

The upstream repository informed the planned request flow. Its code and sample assets are separate from this implementation. [Upstream architecture](https://github.com/saanvireddy/production-agentic-ai/blob/6f3008e/docs/architecture.md)
