import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql
from pypdf import PdfReader

from access import hash_password
from policy_store import index_semantic_embeddings, replace_sections
from read_policy import POLICY_FOLDER, read_sections

EMBEDDING_MODEL_ID = "nomic-ai/nomic-embed-text-v1.5-Q"


ROOT = Path(__file__).resolve().parent
DATABASE_SCRIPTS = ("schema.sql", "seed.sql", "deploy/policy_schema.sql")


def seed_users(connection):
    for username in ("analyst", "admin"):
        existing = connection.execute("SELECT 1 FROM auth.users WHERE username = %s", (username,)).fetchone()
        if existing:
            continue
        password = os.environ[f"{username.upper()}_PASSWORD"]
        if not password:
            raise ValueError(f"Missing initial password for {username}")
        connection.execute(
            "INSERT INTO auth.users (username, hashed_password, role) VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING",
            (username, hash_password(password), username),
        )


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
        connection.execute("GRANT SELECT ON public.employees, public.policy_sections, public.policy_documents TO ops_reader")
        connection.execute("GRANT USAGE ON SCHEMA auth TO ops_reader")
        connection.execute("GRANT SELECT ON auth.users TO ops_reader")
        connection.execute("GRANT USAGE ON SCHEMA audit TO ops_reader")
        connection.execute("GRANT SELECT, INSERT ON audit.chat_sessions, audit.messages TO ops_reader")
        connection.execute("GRANT USAGE, SELECT ON SEQUENCE audit.messages_id_seq TO ops_reader")

        docs_password = os.getenv("DOCS_DB_PASSWORD", "").strip()
        if docs_password:
            docs_exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ops_docs'").fetchone()
            docs_cmd = sql.SQL("ALTER ROLE ops_docs PASSWORD {}") if docs_exists else sql.SQL(
                "CREATE ROLE ops_docs LOGIN PASSWORD {}"
            )
            connection.execute(docs_cmd.format(sql.Literal(docs_password)))
            connection.execute("GRANT USAGE ON SCHEMA public TO ops_docs")
            connection.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.policy_sections, public.policy_documents TO ops_docs")
            connection.execute("REVOKE ALL ON public.employees FROM ops_docs")
            connection.execute("REVOKE ALL ON SCHEMA auth, audit FROM ops_docs")
        seed_users(connection)

        policy_paths = sorted(
            path for path in POLICY_FOLDER.iterdir()
            if path.suffix.lower() in {".md", ".pdf", ".txt"}
        )
        sections = [
            section
            for path in policy_paths
            for section in read_sections(path)
        ]
        if not sections:
            raise ValueError("Expected at least one policy section in policies/")
        replace_sections(connection, sections)
        if os.getenv("USE_SEMANTIC_POLICY") == "1":
            index_semantic_embeddings(connection)

        active_docs = set()
        for path in policy_paths:
            doc_sections = [s for s in sections if s.document == path.name]
            if not doc_sections:
                continue
            active_docs.add(path.name)
            checksum = f"{hashlib.sha256(path.read_bytes()).hexdigest()}:{EMBEDDING_MODEL_ID}"
            num_pages = len(PdfReader(path).pages) if path.suffix.lower() == ".pdf" else 1
            connection.execute(
                """INSERT INTO public.policy_documents (document, checksum, num_pages, num_sections, uploaded_by)
                   VALUES (%s, %s, %s, %s, 'system')
                   ON CONFLICT (document) DO UPDATE SET
                       checksum = EXCLUDED.checksum,
                       num_pages = EXCLUDED.num_pages,
                       num_sections = EXCLUDED.num_sections,
                       updated_at = now()""",
                (path.name, checksum, num_pages, len(doc_sections)),
            )
        stored_docs = {
            row[0] for row in connection.execute("SELECT document FROM public.policy_documents").fetchall()
        }
        for stale_doc in stored_docs - active_docs:
            connection.execute("DELETE FROM public.policy_documents WHERE document = %s", (stale_doc,))


if __name__ == "__main__":
    bootstrap()
