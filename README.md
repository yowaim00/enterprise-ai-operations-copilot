# Enterprise AI Operations Copilot

Ask for a department headcount or a company policy. The local demo uses three fictional employee records and two synthetic policy documents.

## Try the demo

From the repository folder in PowerShell, with Python 3.13 and Docker Desktop running:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\deploy\make_demo_env.py
docker compose --env-file .env.demo up -d --build --wait
.\.venv\Scripts\python.exe .\evaluate.py
```

Open [the local API demo](http://127.0.0.1:8002/docs). Expand **POST /login**, select **Try it out**, then enter username `analyst` and the value of `ANALYST_PASSWORD` from your local `.env.demo`. Copy the returned `access_token` into **Authorize**. Try **POST /chat** with `{"question":"sales employee kitne?"}`.

- `sales employee kitne?` returns a Sales headcount of 2 from PostgreSQL.
- `What about Finance?` with the first response's `session_id` returns a Finance headcount of 1.
- `Annual leave kitni milti hai?` returns the annual-leave section and cites the Markdown file.
- `What is the travel reimbursement limit?` returns the relevant excerpt and cites page 1 of the expense policy PDF.

Both demo users can chat. The `admin` user can also open `GET /admin/status`. The local passwords are generated once and ignored by Git. Compose binds the API to localhost.

## How the answer is built

FastAPI verifies the bearer token and passes the question to LangGraph. The analytics branch runs a parameterized SQL count through a database account with SELECT access. The policy branch uses pgvector to rank section headings and returns quoted text with the original document, section, and PDF page where available. The general branch explains the supported questions.

The demo uses deterministic word vectors with a few aliases and a similarity cutoff. The fixture is small enough for exact vector search. Policy answers use extracted text. Redis keeps the last analytics department per user and session and caches supported first-turn policy replies for 60 seconds.

The default Compose run uses predictable routing for the supported demo. To enable Magnitude as a fallback for less explicit analytics questions, set `USE_LOCAL_MODEL=1` and a reachable `MAGNITUDE_CHAT_URL`. The original `interpret_question.py` still uses the real Windows-local Magnitude service directly and can be run with the earlier practice database. [Architecture and earlier exercises](ARCHITECTURE.md)

Run one deployment at a time on a memory-constrained laptop. `docker compose --env-file .env.demo stop` stops the Compose services while preserving the database volume.

## Tests and observability

```powershell
.\.venv\Scripts\python.exe -W error -m unittest discover -v
.\.venv\Scripts\python.exe .\evaluate.py
docker compose --env-file .env.demo logs --tail=100 api
```

`evaluate.py` checks the live services, routing, access control, Redis, and citation matches on the documented fixtures. `GET /metrics` exposes Prometheus counters and timings. With `TRACE_CONSOLE=1`, the API log associates the route and timing with an OpenTelemetry trace ID.

## Local Kubernetes

Use the dedicated kind context. Terraform manages the `ops-copilot` namespace and its non-secret configuration. The manifests run the API, database, cache, and bootstrap. The Python init container loads the same fixtures used by Compose. [Deployment instructions](deploy/k8s/README.md)

## Reference

The upstream Production-Oriented Agentic AI Platform informed the division between analytics, document retrieval, and routing. This implementation and its demo data were written for Harsh's learning project. [Upstream repository](https://github.com/saanvireddy/production-agentic-ai)
