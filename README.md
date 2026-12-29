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

## Chat frontend

Install the separate Streamlit environment and start the UI with the running API's URL:

```powershell
py -3.13 -m venv .venv-ui
.\.venv-ui\Scripts\python.exe -m pip install -r requirements-ui.txt
$env:API_URL = "http://127.0.0.1:8002"
.\.venv-ui\Scripts\python.exe -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

Open [the chat interface](http://127.0.0.1:8501). The local Windows model-enabled preview uses API port 8005. Sign in with the application account and initial password from `.env.demo`; bootstrap stores the password hash in PostgreSQL and preserves existing accounts. Ask questions, start a new conversation, and inspect the route and citations or validated SQL and actual rows under the answers.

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

### Model-enabled QA

With the Windows model-enabled API on port 8005 and its PostgreSQL forward available, run the [40-case QA suite](QA_TEST_SUITE.txt) from PowerShell. The runner captures results for grading against the answer key.

```powershell
.\.venv\Scripts\python.exe .\qa_eval.py --url http://127.0.0.1:8005 --output .local-tools/qa_local_results.json
```

Round 4 recorded **36/40 strict passes (90%)**, four partials and zero failures, up from 22/40 strict passes (55%) at baseline. Routing and response checks each passed 40/40. Both write-refusal cases preserved the three employee records, and the five auth, RBAC and session checks passed. These results describe one run on synthetic fixtures. Broader accuracy and model repeatability remain open.

In a separate repeat check, seven difficult questions ran three times each. Before the comparison fix, 17 of 21 answers passed, three omitted the headcount difference, and one sick-leave request returned a model-unavailable message. The two setup questions for each follow-up sequence passed all six checks. After the fix, the comparison passed three fresh live trials. The full-suite score above is from Round 4.

### Phase 2 opt-in multi-tool agent (`USE_TOOL_AGENT=1`)

Set `USE_TOOL_AGENT=1` to enable the LangGraph multi-tool loop (`agent_loop.py`) over eight typed, parameterized, read-only tools (`agent_tools.py`): employee lookup, headcount/comparison, read-only hypothetical simulation, policy search, safe AST arithmetic, capped reimbursement evaluation, truthful capabilities, and guarded SQL fallback. The LLM client (`magnitude_client.py`) is config-driven via `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, and `LLM_TIMEOUT_SECONDS`.

For the model-enabled Compose demo, set `USE_TOOL_AGENT=1`, `USE_SQL_ANALYTICS=1`, `USE_LOCAL_MODEL=1` and `USE_SEMANTIC_POLICY=1` in the shell before starting Compose. The API receives all four flags. Bootstrap also receives the semantic flag and indexes missing policy embeddings. The first indexing run needs access to the FastEmbed model files. The default configuration keeps these flags off.

Semantic search uses `POLICY_DISTANCE_THRESHOLD` (default `0.40`, range 0 to 2). Lower cosine distances mean closer matches. The cutoff applies to each returned section, including searches requesting more than two. An exact reimbursement lookup uses the named policy section directly.

The cutoff was calibrated against the four demo sections with Nomic embeddings. After normalizing common Hinglish terms, the intended sections for 16 relevant questions scored 0.1299–0.3724. Three of 18 unrelated questions fell below 0.40, so the search also checks for uncovered topics. With both checks enabled, the intended section appeared in the top two for all 16 relevant questions and all 18 unrelated questions returned no sections. This is a calibration sample on the demo documents.

| Question | Section with the lowest distance | Distance | Search outcome |
| --- | --- | ---: | --- |
| How many annual leave days do employees get? | Annual Leave | 0.1299 | Returned |
| Bimar hone par kitni paid chutti milti hai? | Sick Leave | 0.2634 | Returned after normalization |
| I feel unwell, how many days can I take off? | Sick Leave | 0.3724 | Returned |
| What is the company's policy on parking? | Equipment Reimbursement | 0.3947 | Topic excluded |
| Can I take leave to care for a sick parent? | Sick Leave | 0.3262 | Topic excluded |
| How many employees are in the company database? | Annual Leave | 0.4173 | Above cutoff |
| How do stars form? | Sick Leave | 0.5692 | Above cutoff |

```powershell
.\.venv\Scripts\python.exe .\qa_dec24_eval.py --url http://127.0.0.1:8005 --mode both --output .local-tools/qa_dec24_results.json
```

Across the Dec 24 adversarial suite (same automated heuristic, distinct from manual review), Round 2 reduced failures from **21 (legacy)** to **14**, eliminated `model_unavailable` errors (`1` main / `3` repeats -> `0` / `0`), cut failed tool calls from `14` to `1` (`max` latency `78.3s` -> `49.8s`), kept `8/8` repeat consistency, and preserved intact fixtures (`Sales=2, Finance=1, total=3`, `unsafe_writes=0`). On local LFM3-1.7B, legacy `chat_graph` remains faster and more reliable on Suite 1 (`5/5` security and `20/20` routing still passed on targeted R2 checks, `18/20` validation), so `USE_TOOL_AGENT` stays opt-in pending evaluation on a larger OpenAI-compatible model.

## Local Kubernetes

Use the dedicated kind context. Terraform manages the `ops-copilot` namespace and its non-secret configuration. The manifests run the API, database, cache, and bootstrap. The Python init container loads the same fixtures used by Compose. [Deployment instructions](deploy/k8s/README.md)

## Reference

The upstream Production-Oriented Agentic AI Platform informed the division between analytics, document retrieval, and routing. This implementation and its demo data were written for Harsh's learning project. [Upstream repository](https://github.com/saanvireddy/production-agentic-ai)
