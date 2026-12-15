from fastapi import FastAPI

from database import count_employees
from health import health

app = FastAPI()


@app.get("/health")
def get_health():
    return health()


@app.get("/headcount")
def get_headcount(department: str):
    return {"department": department, "count": count_employees(department)}
