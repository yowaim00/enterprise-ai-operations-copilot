"""Append-only durable chat audit log in PostgreSQL (audit schema).

Degrades gracefully on database errors so audit write issues never take down /chat.
Uses least-privilege ops_reader grants: SELECT/INSERT only, no UPDATE/DELETE.
"""

from __future__ import annotations

import logging
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from db_pool import get_connection

logger = logging.getLogger(__name__)


def record_turn(
    *,
    session_id: UUID,
    username: str,
    question: str,
    answer: str,
    route: str,
    route_method: str,
    cached: bool,
    latency_ms: int,
) -> bool:
    """Persist one user/assistant turn in audit.chat_sessions and audit.messages."""
    try:
        with get_connection(connect_timeout=3) as connection:
            with connection.transaction():
                row = connection.execute(
                    "SELECT username FROM audit.chat_sessions WHERE id = %s",
                    (session_id,),
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO audit.chat_sessions (id, username) VALUES (%s, %s) "
                        "ON CONFLICT (id) DO NOTHING",
                        (session_id, username),
                    )
                    row = connection.execute(
                        "SELECT username FROM audit.chat_sessions WHERE id = %s",
                        (session_id,),
                    ).fetchone()
                if row is None or row[0] != username:
                    logger.warning("audit_session_owner_mismatch")
                    return False

                connection.execute(
                    "INSERT INTO audit.messages "
                    "(session_id, username, role, content, route, route_method, cached, latency_ms) "
                    "VALUES (%s, %s, 'user', %s, %s, %s, %s, %s), "
                    "       (%s, %s, 'assistant', %s, %s, %s, %s, %s)",
                    (
                        session_id,
                        username,
                        question,
                        route,
                        route_method,
                        cached,
                        latency_ms,
                        session_id,
                        username,
                        answer,
                        route,
                        route_method,
                        cached,
                        latency_ms,
                    ),
                )
        return True
    except psycopg.Error:
        logger.warning("audit_write_unavailable")
        return False


def read_session_messages(session_id: UUID, username: str) -> list[dict]:
    """Return durable audit messages strictly scoped to the owning username."""
    try:
        with get_connection(connect_timeout=3, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT role, content, route, route_method, cached, latency_ms, created_at "
                "FROM audit.messages "
                "WHERE session_id = %s AND username = %s "
                "ORDER BY id ASC",
                (session_id, username),
            ).fetchall()
    except psycopg.Error:
        logger.warning("audit_read_unavailable")
        return []
