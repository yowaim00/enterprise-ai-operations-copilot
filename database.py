import psycopg
from dotenv import load_dotenv

from telemetry import tracer

load_dotenv()


@tracer.start_as_current_span("postgres.headcount")
def count_employees(department):
    query = "SELECT COUNT(*) FROM public.employees WHERE department = %s"
    with psycopg.connect(connect_timeout=5) as connection:
        row = connection.execute(query, (department,)).fetchone()
        return row[0]


if __name__ == "__main__":
    print(count_employees("Sales"))
