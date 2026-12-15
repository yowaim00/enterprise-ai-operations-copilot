# Architecture

## Business problem

An internal operations assistant should answer questions backed by structured business records and company documents. Start with synthetic department and employee records and policy documents. An analyst should be able to ask for a department headcount or a policy detail and see the evidence used.

## Requirements

- Return reliable figures for supported database questions and cite the source page for policy answers.
- Restrict access at the API and database layers. Run analytics queries in a read-only database context.
- Make behavior testable with a deterministic local model substitute. Add logs and metrics once there is a request path to observe.

## Current design

FastAPI runs from `main.py`. `GET /health` returns the app's liveness status. `GET /headcount?department=Sales` passes the department to `count_employees()` in `database.py`. Psycopg sends the department as a parameter to the PostgreSQL count query. The route returns the department and count as JSON. The database user can read the employee table.

From the implementation folder in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8001
```

The automated tests cover both routes without needing Docker. To exercise the headcount against PostgreSQL, start the existing `ops-copilot-postgres` container if it is stopped. It publishes `127.0.0.1:55432` and uses the named volume `ops-copilot-postgres-data`. Apply the schema and seed in that order:

```powershell
Get-Content .\schema.sql | docker exec -i ops-copilot-postgres psql -v ON_ERROR_STOP=1 -U postgres -d ops_copilot
Get-Content .\seed.sql | docker exec -i ops-copilot-postgres psql -v ON_ERROR_STOP=1 -U postgres -d ops_copilot
```

For a fresh database, create a login role with `CONNECT` on `ops_copilot`, `USAGE` on `public`, and `SELECT` on `public.employees`. The local setup uses `ops_reader`. Set `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, and `PGPASSWORD` for the application in its Git-ignored `.env` or process environment.

With the app running, `http://127.0.0.1:8001/headcount?department=Sales` should return HTTP 200 and `{"department":"Sales","count":2}`.

## Natural-language headcount

`interpret_question.py` reads a question in the terminal. `magnitude_client.py` sends it to Magnitude's local chat-completions endpoint with a schema for the department. The local model is Liquid LFM3 1.7B Q4 QAT. Python checks that the returned value is Sales or Finance before calling the same PostgreSQL count function used by FastAPI. Model failures and unsupported replies end the request before a database call.

With PostgreSQL and Magnitude running and that model downloaded, run the CLI from the implementation folder:

```powershell
.\.venv\Scripts\python.exe .\interpret_question.py
```

Enter `sales employee kitne?` and expect `Sales headcount: 2`. The CLI tests substitute the model and database, so development checks also run without either service. [Magnitude API documentation](https://github.com/magnitudedev/magnitude/blob/main/docs/api/endpoints.mdx)

## Planned request flow

1. FastAPI accepts a validated question and checks the caller's permission.
2. A LangGraph router selects policy retrieval, read-only SQL, or a general answer.
3. The selected path returns an answer and evidence. The API serializes the result for the client.

PostgreSQL stores the synthetic employees. A future milestone will add pgvector for document retrieval. Redis will be introduced when conversation state or response caching needs it. Local development will start with one service at a time. Streamlit can consume the same API once the backend is working.

## Reference

The upstream repository informed the planned request flow. Its code and sample assets are separate from this implementation. [Upstream architecture](https://github.com/saanvireddy/production-agentic-ai/blob/6f3008e/docs/architecture.md)
