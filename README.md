# Enterprise AI Operations Copilot

An internal AI operations assistant that answers English and Hinglish questions across two company data sources: structured HR records in PostgreSQL (via typed read-only tools and AST-validated SQL) and policy documents in pgvector (via local FastEmbed semantic embeddings with exact quote citations).

The demo uses synthetic data: three fictional employees (`Asha`, `Ravi`, `Meera`) across `Sales` and `Finance`, and two sample policy documents (`policies/leave_policy.md` and `policies/expense_policy.pdf`).

## Key capabilities

- **Multi-tool LangGraph agent (`USE_TOOL_AGENT=1`)**: Eight typed, parameterized, read-only tools (`agent_tools.py`) — employee lookup, headcount/comparison, read-only hypothetical simulation, policy search, safe AST arithmetic, capped reimbursement evaluation, capabilities, and guarded SQL fallback — with per-tool strict `anyOf` JSON schemas (`magnitude_client.py`) and tool-argument repair (`agent_loop.py`).
- **Strict grounding & response validation**: Verbatim policy quote checks (`policy_store.py`), `per_trip` vs `per_year` unit-mismatch protection, employee/department contradiction checks, and conservative fallback summaries (`response_validation.py`).
- **Three-role least-privilege PostgreSQL security**:
  - `postgres`: startup schema and seed (`bootstrap.py`) only — never used by HTTP endpoints.
  - `ops_reader`: `SELECT`-only on `public.employees`, `public.policy_sections`, `public.policy_documents`, and `auth.users`, plus append-only `SELECT, INSERT` (no `UPDATE`/`DELETE`) on `audit.chat_sessions` and `audit.messages`.
  - `ops_docs`: isolated runtime role for admin `/documents` writes (`SELECT, INSERT, UPDATE, DELETE` on `public.policy_sections` and `public.policy_documents` only; zero access to `employees`, `auth`, or `audit`). Fails closed with HTTP `503` if `DOCS_DB_PASSWORD` is unset.
- **Auth & API platform**: PBKDF2-SHA256 (`600,000` rounds), pinned HS256 JWTs (`JWT_SECRET >= 32` bytes, live `is_active` check on every request), per-user Redis fixed-window rate limiting (HTTP `429` + `Retry-After` + `X-RateLimit-*` headers, fail-open if Redis is down), `psycopg_pool` connection pooling (`db_pool.py`), HNSW vector index, and durable `audit` logging (`audit_store.py`).
- **Dynamic RAG management**: Admin `POST /documents` and `DELETE /documents/{filename}` (`.pdf`, `.md`, `.txt`, 10 MB limit, cross-OS path sanitization, `SHA-256 + embedding_model_id` checksum dedup, automatic Redis answer-cache invalidation) plus `GET /documents`.
- **Observability**: 18 Prometheus metrics (`metrics.py`) using route-template labels, RAG similarity drift tracking (`ops_rag_top_score`), 6 alert rules, 16-panel Grafana dashboard, and optional OTLP/Jaeger tracing (`telemetry.py`) under an opt-in Docker Compose `monitoring` profile.
- **Kubernetes & CI hardening**: Non-root container (UID `65532`), K8s `HPA`, `PDB`, default-deny `NetworkPolicy`, NGINX `Ingress`, and `kustomization.yaml` (`deploy/k8s/`), plus GitHub Actions workflows for unit/Compose checks (`ci.yml`), Docker smoke test + Trivy scan (`docker.yml`), and Terraform/`kubeconform`/`promtool` validation (`infra.yml`).

## Quick start (Docker Compose)

With Python 3.13 and Docker Desktop running:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\deploy\make_demo_env.py
docker compose --env-file .env.demo up -d --build --wait
.\.venv\Scripts\python.exe .\evaluate.py
```

Open [http://127.0.0.1:8002/docs](http://127.0.0.1:8002/docs), call **POST /login** with `analyst` (or `admin`) and the generated password from `.env.demo`, and authorize with the returned JWT.

To launch the optional **Prometheus + Grafana + Jaeger** stack on localhost (`9091` / `3001` / `16687`):

```powershell
docker compose --env-file .env.demo --profile monitoring up -d
```

To stop services while keeping the database volume:

```powershell
docker compose --env-file .env.demo stop
```

## Using Gemini or any OpenAI-compatible LLM

`magnitude_client.py` is config-driven and works with local servers (such as Magnitude) or cloud OpenAI-compatible APIs (such as Google Gemini). Embeddings remain local via FastEmbed (`nomic-ai/nomic-embed-text-v1.5-Q`, 768 dimensions) and match the calibrated `POLICY_DISTANCE_THRESHOLD=0.40`.

Add these variables to your local Git-ignored `.env.demo` (never commit API keys):

```env
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_API_KEY=<your-gemini-api-key>
LLM_MODEL=gemini-3.1-flash-lite
LLM_REASONING_EFFORT=minimal
LLM_TIMEOUT_SECONDS=60
```

Enable the full model-powered flags when starting Compose:

```powershell
$env:USE_LOCAL_MODEL = "1"
$env:USE_TOOL_AGENT = "1"
$env:USE_SQL_ANALYTICS = "1"
$env:USE_SEMANTIC_POLICY = "1"
docker compose --env-file .env.demo up -d --build --wait
```

> **Note:** Free-tier hosted APIs may review submitted prompts to improve their service. Keep inputs synthetic when using free tiers.

## Streamlit chat frontend

```powershell
py -3.13 -m venv .venv-ui
.\.venv-ui\Scripts\python.exe -m pip install -r requirements-ui.txt
$env:API_URL = "http://127.0.0.1:8002"
.\.venv-ui\Scripts\python.exe -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501), sign in with `analyst` or `admin`, and inspect the route, citations, or validated SQL and returned rows under each answer.

## API endpoints

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `POST /login` | — | Exchange credentials for a 30-minute HS256 JWT |
| `GET /me` | user | Current authenticated principal and role |
| `POST /chat` | user, rate-limited | Ask the copilot (returns `X-RateLimit-*` headers; `429` over limit) |
| `GET /chat/{session_id}/history` | user | Caller-scoped Redis conversation history |
| `DELETE /chat/{session_id}` | user | Clear caller's Redis session memory (keeps durable `audit.*` log) |
| `POST /documents` | admin | Upload/ingest `.pdf`, `.md`, or `.txt` (10 MB max, dedup, cache invalidation) |
| `GET /documents` | user | List ingested policy documents and metadata |
| `DELETE /documents/{filename}` | admin | Delete a policy document, its sections, and cached answers |
| `GET /headcount` | user (when `REQUIRE_HEADCOUNT_AUTH=1`) | Parameterized department headcount lookup |
| `GET /admin/status` | admin | Role-protected status check |
| `GET /health`, `GET /ready` | — | Liveness and database readiness probes |
| `GET /metrics` | — | Prometheus metrics exposition |

## Example questions

- `sales employee kitne?` → Sales headcount `2` from PostgreSQL
- `What about Finance?` (with `session_id`) → Finance headcount `1`
- `What if 1 employee moves from Sales to Finance?` → read-only simulation (`Sales:Finance` `2:1 → 1:2`, DB untouched)
- `Bimar hone par kitni paid chutti milti hai?` → `10 days` paid sick leave citing `leave_policy.md`
- `What is the travel reimbursement limit?` → `$150 per trip` citing page `1` of `expense_policy.pdf`

## Tests and evaluation

```powershell
.\.venv\Scripts\python.exe -W error -m unittest discover -v
.\.venv\Scripts\python.exe .\evaluate.py
```

Current offline suite: **88/88 tests passing** with `-W error`, covering routing, guardrails, response validation, tool execution, connection pooling, rate limiting, append-only audit isolation, document RBAC/dedup/cache invalidation, Prometheus metrics, and Kubernetes/CI manifest validation.

For live model QA suites, see [QA_TEST_SUITE.txt](QA_TEST_SUITE.txt), `qa_eval.py`, and `qa_dec24_eval.py`.

## Local Kubernetes & CI

- Local `kind` + Terraform + production hardening manifests (`hpa.yaml`, `pdb.yaml`, `networkpolicy.yaml`, `ingress.yaml`, `kustomization.yaml`): [deploy/k8s/README.md](deploy/k8s/README.md).
- Lint config: `pyproject.toml` (`ruff`, Python 3.13).
- Workflows: `.github/workflows/ci.yml`, `.github/workflows/docker.yml`, `.github/workflows/infra.yml`.

## Reference and license

The upstream [Production-Oriented Agentic AI Platform](https://github.com/saanvireddy/production-agentic-ai) informed the high-level division between analytics, RAG retrieval, observability, and Kubernetes hardening. This implementation and its synthetic fixtures were written independently for Harsh's engineering portfolio. Licensed under the [MIT License](LICENSE).
