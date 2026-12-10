from fastapi import FastAPI
from health import health

app = FastAPI()


@app.get("/health")
def get_health():
    return health()