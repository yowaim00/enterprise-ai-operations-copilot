# Learning progress

## Current milestone

Day 2. V0.1 is complete. Harsh saved `health.py` and ran it from PowerShell. A separate verification run produced `{'status': 'healthy'}`. V0.2 is next.

## What we covered

- Day 1 introduced requirements, routing, task dependencies, retries, caching, authorization, and observability.
- Day 2 covered defining and calling a zero-argument function, returning a dictionary, storing its value, and reading a value by key.
- Exercises completed include defining and calling `health()` in the Python REPL and running the same function from a saved file. Saving the returned dictionary and accessing its `status` key were explained with examples.

## Mistakes and corrections

- Calling `health()` before defining it raised `NameError`. Define the function before calling it.
- Entering `def health():` directly at the PowerShell prompt raised a parser error. Start Python with `py -3.13` for interactive Python or run a saved file with `py -3.13 health.py` from PowerShell.
- Running the script before saving it raised a file-not-found error. Harsh created `health.py` in the implementation folder and ran it from that folder.

## Next exercise

Create a local virtual environment for V0.2, then expose the same health status at `GET /health` with FastAPI. Verify HTTP 200 and the JSON response.
