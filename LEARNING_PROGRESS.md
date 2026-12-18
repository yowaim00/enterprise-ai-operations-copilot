# Learning progress

## Current milestone

The V1.0 local demo has been deployed and verified. The reference feature walkthrough is still in progress. The authenticated FastAPI chat answers supported headcount and policy questions, and the earlier terminal exercise uses Magnitude for headcount classification.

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

## Mistakes and corrections

- Calling `health()` before defining it raised `NameError`. Define the function before calling it.
- Entering `def health():` directly at the PowerShell prompt raised a parser error. Start Python with `py -3.13` for interactive Python or run a saved file with `py -3.13 health.py` from PowerShell.
- Running the script before saving it raised a file-not-found error. Harsh created `health.py` in the implementation folder and ran it from that folder.
- Running a relative `.venv` command from the parent folder raised `CommandNotFoundException`. Changing to the implementation folder resolved it.
- Repeating `CREATE TEMP TABLE employees` in the same `psql` session reported that the relation already existed. Queried the existing rows before deciding whether an insert was needed.
- PowerShell could not find `seed.sql` in the parent folder. Used the relative path including the implementation folder.
- The test run reported only the health test. Saved the headcount test in its own module and confirmed discovery by running both tests.

## Next exercise

Harsh traced annual leave through routing, retrieval, and citation, then added a rule/model handoff and a reusable structured model request. Verified the authenticated Windows-local API preview on port 8004 with Magnitude enabled. Added the reference's weighted decision thresholds to the source, with terms adapted to our headcount and policy demo. Verified the weighted rules and tested three ambiguous questions with the real model. The next walkthrough covers document ingestion, embeddings, retrieval, and grounded generation. See the reference feature walkthrough in [ROADMAP.md](ROADMAP.md).
