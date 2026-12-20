# Learning progress

## Current milestone

The V1.0 local demo has been deployed and verified. The reference feature walkthrough has completed hybrid routing, semantic RAG, and read-only natural-language SQL analytics for the supported demo examples. The local model-enabled API preview on port 8005 supports both RAG citations and validated SQL with result rows. The next milestone is the user-facing Streamlit interface.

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

## Mistakes and corrections

- Calling `health()` before defining it raised `NameError`. Define the function before calling it.
- Entering `def health():` directly at the PowerShell prompt raised a parser error. Start Python with `py -3.13` for interactive Python or run a saved file with `py -3.13 health.py` from PowerShell.
- Running the script before saving it raised a file-not-found error. Harsh created `health.py` in the implementation folder and ran it from that folder.
- Running a relative `.venv` command from the parent folder raised `CommandNotFoundException`. Changing to the implementation folder resolved it.
- Repeating `CREATE TEMP TABLE employees` in the same `psql` session reported that the relation already existed. Queried the existing rows before deciding whether an insert was needed.
- PowerShell could not find `seed.sql` in the parent folder. Used the relative path including the implementation folder.
- The test run reported only the health test. Saved the headcount test in its own module and confirmed discovery by running both tests.

## Next exercise

Begin the Streamlit frontend walkthrough. The reference UI calls the existing API with a token, maintains a session and chat history, and displays policy citations and SQL results. Build one small UI element at a time, starting with an app shell and API connection. See [ROADMAP.md](ROADMAP.md).
