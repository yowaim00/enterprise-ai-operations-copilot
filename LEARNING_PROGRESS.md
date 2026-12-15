# Learning progress

## Current milestone

Day 4. V0.1 through V0.3 are complete. The headcount endpoint reads the three synthetic employees from PostgreSQL and returns Sales 2 and Finance 1. Both API tests pass.

## What we covered

- Day 1 introduced requirements, routing, task dependencies, retries, caching, authorization, and observability.
- Day 2 covered defining and calling a zero-argument function, returning a dictionary, storing its value, and reading a value by key.
- Exercises completed include defining and calling `health()` in the Python REPL and running the same function from a saved file. Saving the returned dictionary and accessing its `status` key were explained with examples.
- Harsh created a virtual environment, wrote the FastAPI route, and added a TestClient test that checks both the status code and JSON body. The local HTTP check and automated test passed.
- Day 3 covered the roles of PostgreSQL, SQL, and `psql`. Harsh inspected three synthetic employee rows and ran a headcount query. A separate verification returned 2 Sales employees and 3 employees overall.
- Harsh wrote `count_employees(department)` using a SQL parameter. Python verified Sales 2, Finance 1, and Support 0. The API uses the function for its headcount route.

## Mistakes and corrections

- Calling `health()` before defining it raised `NameError`. Define the function before calling it.
- Entering `def health():` directly at the PowerShell prompt raised a parser error. Start Python with `py -3.13` for interactive Python or run a saved file with `py -3.13 health.py` from PowerShell.
- Running the script before saving it raised a file-not-found error. Harsh created `health.py` in the implementation folder and ran it from that folder.
- Running a relative `.venv` command from the parent folder raised `CommandNotFoundException`. Changing to the implementation folder resolved it.
- Repeating `CREATE TEMP TABLE employees` in the same `psql` session reported that the relation already existed. Queried the existing rows before deciding whether an insert was needed.
- PowerShell could not find `seed.sql` in the parent folder. Used the relative path including the implementation folder.
- The test run reported only the health test. Saved the headcount test in its own module and confirmed discovery by running both tests.

## Next exercise

V0.4 starts with a fixed question and a deterministic model substitute. Learn to validate a structured response before connecting an LLM provider.
