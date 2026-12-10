# Architecture

## Business problem

An internal operations assistant should answer questions backed by structured business records and company documents. Start with synthetic department and employee records and policy documents. An analyst should be able to ask for a department headcount or a policy detail and see the evidence used.

## Requirements

- Return reliable figures for supported database questions and cite the source page for policy answers.
- Restrict access at the API and database layers. Run analytics queries in a read-only database context.
- Make behavior testable with a deterministic local model substitute. Add logs and metrics once there is a request path to observe.

## Current design

V0.1 uses `health.py` to return and print a health status. V0.2 will expose the same status as JSON from a FastAPI route. At this stage, a health response only needs to show that the program can respond. Dependency readiness checks make sense once the API has required dependencies.

## Planned request flow

1. FastAPI accepts a validated question and checks the caller's permission.
2. A LangGraph router selects policy retrieval, read-only SQL, or a general answer.
3. The selected path returns an answer and evidence. The API serializes the result for the client.

PostgreSQL will store records, and pgvector will support document retrieval. Redis will be introduced when conversation state or response caching needs it. Local development will start with one service at a time. Streamlit can consume the same API once the backend is working.

## Reference

The upstream repository informed the planned request flow. Its code and sample assets are separate from this implementation. [Upstream architecture](https://github.com/saanvireddy/production-agentic-ai/blob/6f3008e/docs/architecture.md)
