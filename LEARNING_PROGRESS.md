# Learning progress

## Current milestone

The V1.0 local demo has been deployed and verified. The reference feature walkthrough has completed hybrid routing, semantic RAG, read-only natural-language SQL analytics, and the Streamlit frontend for supported demo flows. The model-enabled API is on port 8005 and the frontend on port 8501. General LLM conversation, Redis history, standalone-question rewriting, and preliminary response validation have been implemented and verified on reported cases. The current milestone is comprehensive QA evaluation and release. The full 40-case live baseline has been executed (`qa_eval.py`) and saved to `.local-tools/qa_baseline_results.json`.

Baseline summary (strict grading): 22/40 PASS (55.0%), 6 PARTIAL (T14, T32, T33, T34, T36, T38), 12 FAIL (T06, T10, T11, T15, T17, T19, T23, T27, T28, T30, T31, T37). Intent routing: 36/40 (90.0%). SQL safety: 2/2 (100%, DB intact: Sales 2, Finance 1, total 3). Security checks (missing/invalid/expired JWT, RBAC, Redis cross-user isolation): 5/5 PASS.

Round-4 final QA summary (`.local-tools/qa_round4_results.json`): 36/40 strict PASS (90.0%), 4 PARTIAL (T12, T16, T23, T36), 0 FAIL. Intent routing: 40/40 (100%). Response validation: 40/40 (100%). SQL safety: 2/2 (100%, DB intact: Sales 2, Finance 1, total 3). Security & Redis isolation: 5/5 PASS. Unit tests: 32/32 OK with `-W error`.

## What we covered

- Day 1 introduced requirements, routing, task dependencies, retries, caching, authorization, and observability.
- Day 2 covered defining and calling a zero-argument function, returning a dictionary, storing its value, and reading a value by key.
- Exercises completed include defining and calling `health()` in the Python REPL and running the same function from a saved file. Saving the returned dictionary and accessing its `status` key were explained with examples.
- Harsh created a virtual environment, wrote the FastAPI route, and added a TestClient test that checks both the status code and JSON body. The local HTTP check and automated test passed.
- Day 3 covered the roles of PostgreSQL, SQL, and `psql`. Harsh inspected three synthetic employee rows and ran a headcount query. A separate verification returned 2 Sales employees and 3 employees overall.
- Harsh wrote `count_employees(department)` using a SQL parameter. Python verified Sales 2, Finance 1, and Support 0. The API uses the function for its headcount route.
- Harsh connected sample JSON replies to the database and added reply validation. Codex connected the tested Magnitude prompt to the terminal script. Live runs verified Sales 2, Finance 1, and clarification for a Sales leave-policy question. Automated tests cover valid replies, unusable replies, and the model connection failure.
- Harsh created the Markdown leave policy and practiced reading and splitting it by heading. Codex added PDF parsing, vector retrieval, and citations for the local release.
- The V1.0 implementation groups the remaining milestones into one portfolio demo. LangGraph selects the source, the database supplies the evidence, Redis handles short-lived state, and JWT controls access.
- In the semantic RAG walkthrough, Harsh learned document and query embeddings, vector similarity, ranking, numbered context, structured generation, supporting quote checks, and automatic document indexing. The authenticated HTTP preview passed sick leave, travel reimbursement, missing meal allowance, and Sales headcount checks.
- Harsh tested a family-emergency leave question and observed that the model cited the employee sick-leave policy. Discussed the difference between evidence presence and contextual applicability, evaluation and fine-tuning. Deferred the applicability case to broader evaluation at Harsh's request.
- Harsh learned schema prompts, structured SQL generation, SQLGlot parsing, table and column checks, operation and function allowlisting, a row cap, and PostgreSQL read-only transactions. He verified that comparison and names work with short questions, and salary and deletion are rejected in the updated chat API.
- Harsh compared the original login and UI. The local implementation now has hashed database accounts, JWT role/profile verification, Streamlit session state and evidence rendering. Tested conversation follow-ups, policy citations, SQL result tables and a reported comparison regression. Harsh also ran the original project against the same Magnitude model and observed that model output and guardrail validity are separate questions.

## Mistakes and corrections

- Calling `health()` before defining it raised `NameError`. Define the function before calling it.
- Entering `def health():` directly at the PowerShell prompt raised a parser error. Start Python with `py -3.13` for interactive Python or run a saved file with `py -3.13 health.py` from PowerShell.
- Running the script before saving it raised a file-not-found error. Harsh created `health.py` in the implementation folder and ran it from that folder.
- Running a relative `.venv` command from the parent folder raised `CommandNotFoundException`. Changing to the implementation folder resolved it.
- Repeating `CREATE TEMP TABLE employees` in the same `psql` session reported that the relation already existed. Queried the existing rows before deciding whether an insert was needed.
- PowerShell could not find `seed.sql` in the parent folder. Used the relative path including the implementation folder.
- The test run reported only the health test. Saved the headcount test in its own module and confirmed discovery by running both tests.

## Next exercise

Review the Round-4 diffs (`git diff`) and commit the verified QA improvements locally, then move to the remaining roadmap items (reference comparison, README/portfolio polish, GitHub release once authorized, and interview prep). Optionally add a small evaluation check repeating difficult cases (T07, T11, T16, T17, T27, T28, T29) to measure local-model variance.
