import os
from pathlib import Path

import psycopg
from psycopg import sql

from policy_store import index_semantic_embeddings, replace_sections
from read_policy import POLICY_FOLDER, read_sections


ROOT = Path(__file__).resolve().parent
DATABASE_SCRIPTS = ("schema.sql", "seed.sql", "deploy/policy_schema.sql")


def bootstrap() -> None:
    password = os.environ["APP_DB_PASSWORD"]
    with psycopg.connect(connect_timeout=5) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('ops-copilot-bootstrap'))")
        for file_name in DATABASE_SCRIPTS:
            connection.execute((ROOT / file_name).read_text(encoding="utf-8"))

        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ops_reader'").fetchone()
        command = sql.SQL("ALTER ROLE ops_reader PASSWORD {}") if exists else sql.SQL(
            "CREATE ROLE ops_reader LOGIN PASSWORD {}"
        )
        connection.execute(command.format(sql.Literal(password)))
        connection.execute("GRANT USAGE ON SCHEMA public TO ops_reader")
        connection.execute("GRANT SELECT ON public.employees, public.policy_sections TO ops_reader")

        sections = [
            section
            for path in sorted(POLICY_FOLDER.iterdir())
            if path.suffix.lower() in {".md", ".pdf"}
            for section in read_sections(path)
        ]
        if not sections:
            raise ValueError("Expected at least one policy section in policies/")
        replace_sections(connection, sections)
        if os.getenv("USE_SEMANTIC_POLICY") == "1":
            index_semantic_embeddings(connection)


if __name__ == "__main__":
    bootstrap()
