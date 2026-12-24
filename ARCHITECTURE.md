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

## Authenticated chat

1. FastAPI validates the request, checks the JWT, and loads the previous department from Redis when a session ID is present.
2. LangGraph routes the question to policy retrieval, a parameterized headcount query, or general help. The classifier checks policy terms before analytics terms. A configured Magnitude service can classify ambiguous analytics wording.
3. For policies, PostgreSQL ranks normalized heading vectors with cosine distance. Exact excerpt and citation are returned together. Markdown citations include a heading and PDF citations also include a page. The search checks for a relevant and unambiguous match.
4. Redis stores the previous analytics department for an hour and first-turn policy answers for one minute. The API records the route, cache status, and request duration in logs and metrics. When the console exporter is enabled, the request span contains the database operation as a child span.

PostgreSQL stores the synthetic employees and policy sections. The local app role uses SELECT privileges. Bootstrap uses a separate administrative connection, applies the schemas and loads data in one transaction, and prepares the application role. The application uses the same bootstrap in Compose and during Kubernetes startup.

The local release is a bounded demonstration over synthetic records. The policy index uses deterministic lexical embeddings, and policy answers quote the selected source text. See the [README](README.md) for runnable examples. The model-enabled preview adds semantic retrieval and a dedicated Streamlit frontend. Cloud provisioning and production identity remain future extensions.

### Semantic policy walkthrough

The Windows-local preview can enable `USE_SEMANTIC_POLICY=1` for bootstrap and the API. Bootstrap synchronizes the documents by document, heading and page. It reuses the stored semantic embedding when the text is unchanged, clears changed vectors, removes stale sections, and indexes sections that lack vectors using the quantized Nomic embedding model (768 dimensions). These steps run in the bootstrap transaction.

The semantic policy node embeds the question, retrieves up to two policy sections by cosine distance, constructs numbered context, and calls Magnitude for a structured answer and a list of source IDs and supporting quotes. The application checks each cited quote against its section and deduplicates the citations. This validates the cited evidence's presence; it does not establish that every generated claim is supported. The default demo still uses its lexical, extractive policy route. The local model and embedding cache must be available when enabling semantic mode.

### Read-only analytics walkthrough

The model-enabled preview can enable `USE_SQL_ANALYTICS=1`. LangGraph routes employee data and reporting questions to `run_sql_analytics()`. Magnitude receives the allowlisted employee schema and proposes a SQL query. SQLGlot parses a single SELECT, checks nested operations and supported functions, restricts table and column names, explicitly qualifies tables with public, and caps the returned rows at 100. The analytics pipeline checks common write intents before calling the model. PostgreSQL execution validates again and runs as `ops_reader` in a read-only transaction with a five-second statement timeout.

The local model normally summarizes the database rows. For explicit comparisons with two grouped department counts, Python reports both counts and their difference or a tie. The validator independently derives the allowed difference from the same rows. The authenticated chat response includes the executed SQL and result rows so the result can be inspected independently of the generated summary. Unsupported queries and attempted writes return no SQL or rows. The default demo retains its parameterized headcount path. The model-enabled preview has been verified with supported synthetic questions. Broader query and summary accuracy remain part of evaluation.

### Database-backed authentication and UI

Following the reference authentication design, bootstrap creates and seeds `auth.users` with PBKDF2-SHA256 password hashes, roles and active status for the two initial application accounts. Existing accounts are preserved on repeated bootstrap. The initial passwords are supplied only to bootstrap; the API uses the read-only database account to load users and the JWT signing secret to issue and verify tokens. Each protected request checks that the account is still active and uses its current database role. The analytics allowlist excludes the authentication schema. `/me` returns only the authenticated username and role; login also returns the token lifetime.

The Streamlit UI calls the authenticated HTTP API and keeps its token in per-session state. It verifies the current profile through `/me` and clears invalid sessions and logout state. The UI dependencies are isolated in `.venv-ui` using `requirements-ui.txt`.

### Conversation history

Redis retains up to ten question-answer turns with a one-hour TTL, scoped to the authenticated username and chat session ID. The history endpoint returns the caller's own messages. The model-enabled general node receives up to six prior turns. A contextualization node rewrites dependent questions before routing, preserving common department-only follow-up intent through deterministic substitution. The API exposes the standalone interpretation and the frontend shows it when it differs from the original. Original write requests bypass rewriting. Model-based rewriting is still subject to intent-preservation evaluation.

### Response validation walkthrough

A final graph node validates numeric claims against the cited policy body or returned SQL rows. SQL summaries must also use at least some returned data. If the check fails, the response falls back to the available evidence with a visible validation warning. The policy quote check accepts a section heading together with exact supporting body text. An employee-data scope check also prevents out-of-domain model routes from initiating dynamic SQL. These checks detect a subset of grounding problems; broader question intent and semantic applicability still need evaluation.

### Local QA

The final validation node in response_validation.py checks numeric claims against cited policy text or returned SQL rows. It supports a bounded set of derived policy values, such as the sum of two cited allowances. SQL summaries can be grounded by numbers or matching names and departments. These checks cover specific grounding signals, with semantic applicability still subject to evaluation.

qa_eval.py records routes, SQL, rows, citations and validation results for the 40-case suite and keeps the specified conversation groups together. Round 4 recorded 36/40 strict passes and four partials. Routing and validation each passed 40/40, and the read-only snapshots confirmed intact fixtures.

### Phase 2 opt-in multi-tool agent

When `USE_TOOL_AGENT=1`, `main.py` invokes `agent_loop.tool_agent_graph` (`START -> guard -> {validate | agent_step} -> {execute_tool -> {agent_step | finalize} | finalize} -> validate -> END`) instead of legacy `chat_graph`, and persists verified per-user Redis `session_state` (`ops:state:{username}:{session_id}`) in `session_store.py`. `agent_tools.py` exposes eight typed read-only tools backed by `%s`-parameterized helpers in `database.py` (`SET TRANSACTION READ ONLY`, `statement_timeout = '5s'`, explicit `search_path`). `magnitude_client.py` reads `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, and `LLM_TIMEOUT_SECONDS`, distinguishes `ModelTimeoutError` from `ModelJSONError`, and retries truncated/invalid JSON once.

`agent_loop.py` merges `id`-keyed employee rows across sequential lookups, keeps `evidence_text` strictly to verbatim policy excerpts, and passes tool-computed numbers via `extra_evidence_numbers` to `validate_response()`. `sql_guardrails.py` blocks move/transfer writes while exempting non-destructive hypotheticals; `sql_analytics.py` blocks unavailable HR aliases via regex (`_FORBIDDEN_FAKE_ALIAS_PATTERN`). `qa_dec24_eval.py` automates the 40-question adversarial Dec 24 suite plus `8x3` repeats with transparent heuristic grading (distinct from manual review). Unit-mismatch checks in `response_validation.py` require expense/currency context so mixed `top_k=4` leave searches do not trigger false positives.

## Reference

The upstream repository informed the planned request flow. Its code and sample assets are separate from this implementation. [Upstream architecture](https://github.com/saanvireddy/production-agentic-ai/blob/6f3008e/docs/architecture.md)
