"""Runtime policy document management (admin upload, list, delete) with least-privilege DB role."""

from __future__ import annotations

import hashlib
import io
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

import psycopg
from psycopg.rows import dict_row
from pypdf import PdfReader

from db_pool import get_connection
from policy_store import encode_terms, policy_terms
from read_policy import PolicySection

SUPPORTED_EXTENSIONS = frozenset({".pdf", ".md", ".txt"})
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
EMBEDDING_MODEL_ID = "nomic-ai/nomic-embed-text-v1.5-Q"


class DocumentManagementDisabled(RuntimeError):
    """Raised when DOCS_DB_PASSWORD is not configured for runtime document writes."""


def _clean_text(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clean_filename(raw_name: str, *, allow_strip: bool = True) -> str:
    """Normalize and validate uploaded or target document filenames safely across OS paths."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("Filename is required.")
    stripped = raw_name.strip()
    basename = re.split(r"[\\/]", stripped)[-1].strip()
    if not allow_strip and (basename != stripped or ".." in stripped):
        raise ValueError("Invalid document filename.")
    if not basename or basename in {".", ".."} or "\x00" in basename or ".." in basename:
        raise ValueError("Invalid document filename.")
    if Path(basename).suffix.lower() not in SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"Unsupported file type; allowed: {allowed}.")
    if len(basename) > 180:
        raise ValueError("Filename is too long (max 180 characters).")
    return basename


def extract_sections_from_bytes(filename: str, data: bytes) -> tuple[int, list[PolicySection]]:
    """Parse PDF/Markdown/TXT bytes into citable PolicySection records."""
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        num_pages = len(reader.pages)
        sections: list[PolicySection] = []
        for page_num, page in enumerate(reader.pages, start=1):
            raw_text = (page.extract_text() or "").replace("\x00", "")
            lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
            if not lines:
                continue
            if len(lines) >= 2:
                heading, body = lines[0], _clean_text(" ".join(lines[1:]))
            else:
                heading, body = f"Page {page_num}", _clean_text(lines[0])
            if body:
                sections.append(PolicySection(filename, heading, body, page=page_num))
        return num_pages, sections

    text = _clean_text(data.decode("utf-8", errors="replace"))
    if not text:
        return 1, []
    if suffix == ".txt":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        heading = lines[0][:120] if len(lines) >= 2 else Path(filename).stem
        body = "\n".join(lines[1:]).strip() if len(lines) >= 2 else text
        return 1, [PolicySection(filename, heading, body)]

    # Markdown: prefer ## sections, fallback to a single section if no ## headings exist.
    md_sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            md_sections.append((line[3:].strip(), []))
        elif md_sections:
            md_sections[-1][1].append(line)
    parsed = [
        PolicySection(filename, heading, "\n".join(lines).strip())
        for heading, lines in md_sections
        if heading and any(item.strip() for item in lines)
    ]
    if parsed:
        return 1, parsed
    first = text.splitlines()[0].lstrip("# ").strip() or Path(filename).stem
    return 1, [PolicySection(filename, first[:120], text)]


@contextmanager
def docs_connection(connect_timeout: int = 5):
    """Open a scoped connection as ops_docs (policy tables only; no employees/auth/audit)."""
    password = os.getenv("DOCS_DB_PASSWORD", "").strip()
    if not password:
        raise DocumentManagementDisabled(
            "Document management is disabled; configure DOCS_DB_PASSWORD."
        )
    user = os.getenv("DOCS_DB_USER", "ops_docs").strip() or "ops_docs"
    with psycopg.connect(user=user, password=password, connect_timeout=connect_timeout) as connection:
        yield connection


def _compute_checksum(data: bytes) -> str:
    return f"{hashlib.sha256(data).hexdigest()}:{EMBEDDING_MODEL_ID}"


def _write_document(
    connection,
    *,
    filename: str,
    data: bytes,
    uploaded_by: str,
    force: bool,
    embed_fn: Callable[[str], list[float]] | None,
) -> dict[str, Any]:
    checksum = _compute_checksum(data)
    with connection.transaction():
        if not force:
            existing = connection.execute(
                "SELECT checksum, num_pages, num_sections FROM public.policy_documents WHERE document = %s",
                (filename,),
            ).fetchone()
            if existing and existing[0] == checksum:
                return {
                    "document": filename,
                    "status": "unchanged",
                    "num_pages": int(existing[1]),
                    "num_sections": int(existing[2]),
                }

        num_pages, sections = extract_sections_from_bytes(filename, data)
        if not sections:
            raise ValueError("No extractable text found (scanned PDFs need OCR first).")
        keys = {(s.document, s.section, s.page or 0) for s in sections}
        if len(keys) != len(sections):
            raise ValueError("Policy sections must have unique headings per page.")

        use_semantic = embed_fn is not None or os.getenv("USE_SEMANTIC_POLICY") == "1"
        if use_semantic and embed_fn is None:
            from embeddings import embed_document

            embed_fn = embed_document

        connection.execute("DELETE FROM public.policy_sections WHERE document = %s", (filename,))
        for section in sections:
            lexical = encode_terms(policy_terms(section.section))
            semantic = str(embed_fn(section.section + "\n" + section.text)) if use_semantic and embed_fn else None
            connection.execute(
                """INSERT INTO public.policy_sections
                   (document, section, body, page, embedding, semantic_embedding)
                   VALUES (%s, %s, %s, %s, %s::vector, %s::vector)""",
                (section.document, section.section, section.text, section.page or 0, lexical, semantic),
            )

        connection.execute(
            """INSERT INTO public.policy_documents (document, checksum, num_pages, num_sections, uploaded_by, updated_at)
               VALUES (%s, %s, %s, %s, %s, now())
               ON CONFLICT (document) DO UPDATE SET
                   checksum = EXCLUDED.checksum,
                   num_pages = EXCLUDED.num_pages,
                   num_sections = EXCLUDED.num_sections,
                   uploaded_by = EXCLUDED.uploaded_by,
                   updated_at = now()""",
            (filename, checksum, num_pages, len(sections), uploaded_by),
        )
    return {
        "document": filename,
        "status": "ingested",
        "num_pages": num_pages,
        "num_sections": len(sections),
    }


def ingest_document_bytes(
    filename: str,
    data: bytes,
    uploaded_by: str,
    *,
    force: bool = False,
    connection=None,
    embed_fn: Callable[[str], list[float]] | None = None,
) -> dict[str, Any]:
    """Validate, dedupe by checksum+model, embed, and atomically upsert a policy document."""
    safe_name = clean_filename(filename, allow_strip=True)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File too large (max 10 MB).")
    if not data:
        raise ValueError("Uploaded file is empty.")

    if connection is not None:
        return _write_document(
            connection,
            filename=safe_name,
            data=data,
            uploaded_by=uploaded_by,
            force=force,
            embed_fn=embed_fn,
        )
    with docs_connection() as conn:
        return _write_document(
            conn,
            filename=safe_name,
            data=data,
            uploaded_by=uploaded_by,
            force=force,
            embed_fn=embed_fn,
        )


def list_documents() -> list[dict[str, Any]]:
    """List ingested policy documents via read-only ops_reader connection pool."""
    with get_connection(connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            "SELECT document, checksum, num_pages, num_sections, uploaded_by, updated_at "
            "FROM public.policy_documents ORDER BY document ASC"
        ).fetchall()
    return [
        {
            "document": row["document"],
            "checksum": row["checksum"],
            "num_pages": int(row["num_pages"]),
            "num_sections": int(row["num_sections"]),
            "uploaded_by": row["uploaded_by"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] is not None else None,
        }
        for row in rows
    ]


def delete_document(filename: str, *, connection=None) -> bool:
    """Atomically remove a policy document and all of its sections."""
    safe_name = clean_filename(filename, allow_strip=False)

    def _run(conn) -> bool:
        with conn.transaction():
            conn.execute("DELETE FROM public.policy_sections WHERE document = %s", (safe_name,))
            deleted = conn.execute(
                "DELETE FROM public.policy_documents WHERE document = %s", (safe_name,)
            ).rowcount
            return bool(deleted)

    if connection is not None:
        return _run(connection)
    with docs_connection() as conn:
        return _run(conn)
