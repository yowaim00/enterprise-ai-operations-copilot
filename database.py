import time

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from db_pool import get_connection
from metrics import GUARDRAIL_BLOCKS, SQL_LATENCY, SQL_QUERIES
from sql_guardrails import validate_sql
from telemetry import tracer

load_dotenv()


@tracer.start_as_current_span("postgres.headcount")
def count_employees(department):
    query = "SELECT COUNT(*) FROM public.employees WHERE department = %s"
    with get_connection(connect_timeout=5) as connection:
        row = connection.execute(query, (department,)).fetchone()
        return row[0]


@tracer.start_as_current_span("postgres.analytics_query")
def execute_read_only_query(query):
    validated_query = validate_sql(query)
    if validated_query is None:
        GUARDRAIL_BLOCKS.labels(guardrail="sql", reason="invalid_sql").inc()
        SQL_QUERIES.labels(outcome="blocked").inc()
        return None

    started = time.perf_counter()
    try:
        with get_connection(connect_timeout=5, row_factory=dict_row) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL statement_timeout = '5s'")
                connection.execute("SET LOCAL search_path TO pg_catalog, public")
                rows = connection.execute(validated_query).fetchall()
        SQL_QUERIES.labels(outcome="ok").inc()
        return rows
    except Exception:
        SQL_QUERIES.labels(outcome="error").inc()
        raise
    finally:
        SQL_LATENCY.observe(time.perf_counter() - started)


def _normalize_text_list(values):
    if values is None:
        return []
    items = [values] if isinstance(values, str) else list(values)
    normalized = []
    for item in items:
        if isinstance(item, str) and item.strip():
            normalized.append(item.strip())
    return normalized


def _escape_like_prefix(prefix):
    return (
        prefix.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


@tracer.start_as_current_span("postgres.fetch_employees")
def fetch_employees(
    department=None,
    name=None,
    exclude_names=None,
    exclude_departments=None,
    name_prefix=None,
):
    conditions = []
    params = []

    if isinstance(department, str) and department.strip():
        conditions.append("LOWER(department) = LOWER(%s)")
        params.append(department.strip())

    if isinstance(name, str) and name.strip():
        conditions.append("LOWER(name) = LOWER(%s)")
        params.append(name.strip())

    excluded_names = _normalize_text_list(exclude_names)
    if excluded_names:
        placeholders = ", ".join(["LOWER(%s)"] * len(excluded_names))
        conditions.append(f"LOWER(name) NOT IN ({placeholders})")
        params.extend(excluded_names)

    excluded_departments = _normalize_text_list(exclude_departments)
    if excluded_departments:
        placeholders = ", ".join(["LOWER(%s)"] * len(excluded_departments))
        conditions.append(f"LOWER(department) NOT IN ({placeholders})")
        params.extend(excluded_departments)

    if isinstance(name_prefix, str) and name_prefix.strip():
        conditions.append("LOWER(name) LIKE LOWER(%s) ESCAPE '\\'")
        params.append(f"{_escape_like_prefix(name_prefix.strip())}%")

    query = "SELECT id, name, department FROM public.employees"
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY id LIMIT 100"

    with get_connection(connect_timeout=5, row_factory=dict_row) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout = '5s'")
            connection.execute("SET LOCAL search_path TO pg_catalog, public")
            return connection.execute(query, tuple(params)).fetchall()


@tracer.start_as_current_span("postgres.fetch_department_counts")
def fetch_department_counts():
    query = (
        "SELECT department, COUNT(*) AS count "
        "FROM public.employees "
        "GROUP BY department "
        "ORDER BY department LIMIT 100"
    )
    with get_connection(connect_timeout=5, row_factory=dict_row) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout = '5s'")
            connection.execute("SET LOCAL search_path TO pg_catalog, public")
            rows = connection.execute(query).fetchall()
            return [
                {"department": row["department"], "count": int(row["count"])}
                for row in rows
            ]


if __name__ == "__main__":
    print(count_employees("Sales"))
