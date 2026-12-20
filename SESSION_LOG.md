# Session log

## Day 1 · Conceptual design

Harsh reviewed the internal assistant problem, routing, dependencies, reliability, caching, access control, and observability in the previous conversation.

## Day 2 · Reference study and Python setup

- Inspected the existing source snapshot and created the sibling reference clone. Checked upstream `main` history with `git log --reverse`. The first of five public commits already contains the core platform, so earlier component order is unknown.
- Verified Python 3.13.3, Git, pip, and Docker CLI and Compose. Docker engine was unreachable during inspection. No services or dependencies were installed.
- Harsh ran a Python REPL health exercise. Fixed an undefined-name error by defining the function first and a PowerShell parser error by using the Python prompt.
- After Harsh confirmed the location, ran `git init --initial-branch=main` in `enterprise-ai-operations-copilot/`. Created `AGENTS.md`, `LEARNING_PROGRESS.md`, `ARCHITECTURE.md`, `ROADMAP.md`, and `SESSION_LOG.md`.
- Harsh created `health.py` and ran it from PowerShell after resolving a file-not-found error. Reviewed the saved code and independently ran `py -3.13 .\health.py`. It exited successfully and printed `{'status': 'healthy'}`.
- Closed V0.1 and recorded it in the first local Git commit. Next is a virtual environment and the FastAPI health endpoint.

## Day 2 · FastAPI health endpoint

- Harsh created `.venv`, added the route in `main.py`, and used a main guard in `health.py` to print only when running the script directly.
- Checked the live request to `http://127.0.0.1:8000/health`. It returned HTTP 200 and `{"status":"healthy"}`.
- Harsh wrote `test_health.py`. The API test passed with `python -m unittest -v`. The first run produced a Starlette warning about `httpx`. Installed the supported `httpx2` dependency in the project environment and reran the test successfully.
- Recorded the verified direct dependency versions in `requirements.txt`, added `.gitignore` for local artifacts, and documented the run commands. Next is V0.3, a PostgreSQL headcount query over synthetic data.

## Day 3 · Local PostgreSQL

- Docker Desktop was stopped. Started it with `docker desktop start` and verified the engine responded.
- Started the official `postgres:16-alpine` image as `ops-copilot-postgres` with database `ops_copilot` and named volume `ops-copilot-postgres-data`. The container has no published host port.
- Verified PostgreSQL 16.16 by running `SELECT version();` through `docker exec` and `psql`.
- Harsh connected with `psql`, inspected three rows in a temporary employee table, and ran a filtered count. A separate temporary session verified 2 Sales employees and 3 total.
- Codex saved the permanent table definition in `schema.sql` and applied it with `psql`. A separate connection confirmed that `public.employees` exists and has zero rows. Next is adding a repeatable synthetic seed.
- Harsh created and applied `seed.sql`. A fresh `psql` session confirmed three synthetic employees and a Sales headcount of 2. Reapplying the file returned `INSERT 0 0` and kept the table at three rows.
- Harsh installed Psycopg. Codex added `python-dotenv`, configured a local Git-ignored `.env` for the `ops_reader` account, and started PostgreSQL with the original named volume and a port bound to `127.0.0.1:55432`. The previous container is stopped under `ops-copilot-postgres-unpublished`.
- Verified through Psycopg that the configured account reads a Sales count of 2 and has no INSERT, UPDATE, or DELETE privilege on `public.employees`. Recorded both Python dependency versions in `requirements.txt`.
- Harsh added `database.py`. Ran it from PowerShell and checked the reusable function against three departments. Sales returned 2, Finance 1, and an unmatched department returned 0.

## Day 4 · Headcount API

- The server on port 8000 returned 404 for `/headcount`. The saved `main.py` only registered `/health`.
- Added the route in `main.py` and started the updated app on localhost port 8001. Live requests returned HTTP 200 with Sales 2 and Finance 1.
- Harsh reported a run that discovered only the health test. Codex saved the headcount test and verified both tests with `python -W error -m unittest discover -v`. The headcount test verifies the HTTP contract with a stubbed database function. A separate live request confirmed the PostgreSQL-backed Sales result.

## V0.4 · Question input and sample replies

- Harsh wrote `interpret_question.py` to parse a sample JSON reply, then connected the resulting department to `count_employees()`.
- Added terminal input and an exact-match lookup for two sample replies. `sales employee kitne?` returned the fallback, which showed where a future model will handle different phrasing. Independently ran both known questions and the unmatched phrase and verified the expected outputs.
- Harsh added the allowed-department check. An in-memory verification confirmed the count function ran for Sales and was skipped for HR and a reply with no department.
- Harsh added invalid JSON handling. During the exercise the Sales question was edited instead of its sample reply, so lookup returned the unmatched-question message. Restored the question and verified both the real Sales count and the clarification for a plain-text reply.
- Harsh installed Liquid LFM3 1.7B Q4 in Magnitude. Verified the model through the local chat-completions API. The first prompt misclassified a leave-policy question as Sales. An explicit unsupported category and examples correctly handled two headcount questions, two policy questions, and a question with no department. The CLI still uses sample replies.
- Replaced the sample lookup with the local Magnitude request and kept validation before the database call. Verified the complete terminal path with Sales, Finance, and a Sales leave-policy question. All five automated tests passed with warnings treated as errors.

## V0.5 to V1.0 · Local release

- Used Harsh's Markdown policy and section-reading exercise. Added a synthetic two-page expense PDF, inspected both rendered pages, and connected section and page citations to pgvector retrieval. Archived the older duplicate reader under the ignored `.local-tools/lesson-backups/` directory.
- Added the LangGraph workflow, fixed SQL headcount, JWT roles, Redis memory and cache, and OpenTelemetry spans and Prometheus metrics. Verified the database role can read the data with SELECT and checked that it has no test-table write permissions.
- Built the Compose stack with a separate database volume and generated local credentials. Nine automated tests passed. The live harness verified login, access control, analytics, Redis behavior, metrics, and 4/4 policy citation examples.
- Created the dedicated kind cluster, applied a Terraform plan for two local resources, and confirmed a subsequent plan had no changes. When kind's default multi-platform load failed, exported a Linux amd64 image archive and imported that archive. The API rollout and the same live evaluation passed through the localhost port forward.
- Added a GitHub Actions workflow for the local test and build commands. The hosted workflow requires a GitHub remote. Deployment used local Docker and Kubernetes only.
- Kept the Kubernetes demo running and stopped the duplicate Compose stack after verification. The separate Magnitude CLI retry returned HTTP 409 because its model needed more free GPU memory. The deployed configuration uses deterministic routing and extractive policy answers.

## Reference feature walkthrough · Hybrid routing

- Harsh separated heuristic selection from the model fallback, generalized the existing Magnitude request, and added a three-way route schema. The permanent hybrid routing test passed along with the nine previous tests.
- A real Magnitude request selected the policy route for the meal-allowance question. Added the route method to the graph state and API response.
- Built the local `ops-copilot:router-preview` image and rolled it out to the existing kind cluster. Reconnected the local port forward, verified all four policy citation examples, and confirmed the live Sales response contains `route_method: heuristic`. The preview retains the deployed deterministic routing configuration.
- Magnitude rejected the Docker host-address API request with HTTP 421. Started a Windows-local model-enabled API preview at port 8004 using localhost-only forwards to the existing Kubernetes database and Redis. The authenticated API returned `heuristic` for Sales and `llm` for the meal-allowance policy question. The policy response requested clarification because the fixture has no meal-allowance information.
- Added weighted rule scoring and the reference's score thresholds to the source. The first real-model check incorrectly classified "Finance team size?" as policy. Added explicit examples to the classifier prompt, then verified that this question selected analytics/Finance and that the meal-allowance and Sales leave questions selected policy. The weighted-source changes were independently checked in Python.
- All twelve automated tests passed. Refreshed the Windows-local preview on port 8004 and verified the authenticated API returned Finance headcount 1 with `route_method: llm` and a remote-work clarification with `route_method: heuristic`.

## Reference feature walkthrough - Grounded policy answers (in progress)

- Harsh added the local Nomic embedding wrappers, a 768-dimensional semantic vector column, and the indexing function. Verified that all four policy sections have semantic embeddings.
- Harsh added `retrieve_semantic_sections()`. Read-only PostgreSQL checks for sick leave, annual leave, and business travel each returned the expected section first and a second ranked section.
- Harsh extended `request_structured_reply()` with an optional token limit and added `request_policy_answer()`. Three simulated request checks passed, preserving the 60-token limit for classification and using 160 for policy generation. All twelve existing tests passed.
- The live generation check could not connect to Magnitude. Next is testing the numbered excerpts with the local model and validating returned evidence before connecting the generation function to the policy route.
- Harsh opened Magnitude. The initial request timed out; a retry returned a correct sick-leave quote with a confusing answer. A revised grounding prompt and restricted source IDs returned 10 days of sick leave with the exact quote and correctly refused the unsupported meal allowance question. The revised prompt was tested in memory and is pending Harsh's source edit.
- Saved the revised prompt and source ID enum. Verified the complete retrieval-to-model sequence in a temporary Python check against PostgreSQL and Magnitude. Sick leave returned the exact stored quote and source ID 1, and meal allowance returned source ID 0 and an empty quote. The next exercise extracts the formatting step into a reusable function for the policy route.
- Harsh added `build_policy_context()`. Checks for zero, one, and two retrieved rows passed. Next is validating the model's selected source and supporting quote.
- Saved `validate_policy_reply()` and checked one valid and nine invalid replies, including invented quotes, mismatched sources, missing evidence, and malformed source IDs. All checks passed. Next is composing retrieval, context, model, and validation into one callable operation.
- Added `generate_policy_reply()` at Harsh's request. It also checks that the generated answer is nonempty text. Three live checks through PostgreSQL and Magnitude passed: 10 days sick leave, $150 travel reimbursement, and no result for meal allowance. Next is connecting the function to the LangGraph policy node and preserving source citations and failure handling.
- Connected the semantic RAG function to the LangGraph policy node behind `USE_SEMANTIC_POLICY=1`. An authenticated FastAPI TestClient check with the actual local database and Magnitude returned HTTP 200 for sick leave with its Markdown citation, travel reimbursement with PDF page 1, and missing meal allowance with no citations. Three simulated policy node checks and all twelve existing tests passed. This was a local verification; the deployed preview still requires refresh, and bootstrap must preserve or regenerate semantic embeddings.
- Updated bootstrap and document synchronization to preserve semantic vectors for unchanged sections, invalidate changed sections, add new sections, and remove absent sections. With `USE_SEMANTIC_POLICY=1`, bootstrap embeds just the missing vectors. Verified the update, add, removal, and repeated-index cases in a rolled-back synthetic PostgreSQL transaction; actual bootstrap then preserved all four original embeddings. All twelve existing tests passed. Next is the Windows-local API preview with the semantic policy flag enabled.
- Started the Windows-local semantic preview at port 8004 using localhost forwards to the existing PostgreSQL and Redis services and the running Magnitude model. Readiness returned 200. Authenticated HTTP requests verified sick leave (10 days), travel ($150 with page 1), unsupported meal allowance (no sources), and Sales headcount (2). Both `USE_LOCAL_MODEL` and `USE_SEMANTIC_POLICY` are enabled in this preview; the next step is Harsh's interactive check in Swagger.
- Harsh tested "my dad is admitted in hospital i have want leave" and received the employee sick-leave allowance. The quote exists but does not establish leave eligibility for caring for a family member. Harsh requested deferring this case to evaluation and keeping the existing learning roadmap. He confirmed the supported-question check and moved on to read-only analytics.
