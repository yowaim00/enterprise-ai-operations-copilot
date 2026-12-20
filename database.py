import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from sql_guardrails import validate_sql
from telemetry import tracer

load_dotenv()


@tracer.start_as_current_span("postgres.headcount")
def count_employees(department):
    query = "SELECT COUNT(*) FROM public.employees WHERE department = %s"
    with psycopg.connect(connect_timeout=5) as connection:
        row = connection.execute(query, (department,)).fetchone()
        return row[0]


@tracer.start_as_current_span("postgres.analytics_query")
def execute_read_only_query(query):
    validated_query = validate_sql(query)
    if validated_query is None:
        return None

    with psycopg.connect(connect_timeout=5, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SET LOCAL search_path TO pg_catalog, public")
        return connection.execute(validated_query).fetchall()


if __name__ == "__main__":
    print(count_employees("Sales"))
