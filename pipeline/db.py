"""Database connections.

Two connections, two rules:
- the SOURCE is opened with default_transaction_read_only=on, so the server itself refuses any write,
  even one made by mistake;
- the WAREHOUSE is ours. Every session runs in UTC so that timestamps print the same everywhere;
  the business date is always computed explicitly with AT TIME ZONE 'Asia/Tashkent'.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg

from .config import SQL_DIR, Settings

PIPELINE_SCHEMAS = ("stg", "core", "mart", "ml", "meta")
LOCK_KEY = 482_301_118  # any constant: pg_advisory_lock(key) lets only one pipeline step run at a time


def connect_source(s: Settings) -> psycopg.Connection:
    return psycopg.connect(
        **s.src,
        options="-c default_transaction_read_only=on -c timezone=UTC",
        application_name="sales_pipeline_extract",
        connect_timeout=15,
    )


def connect_dw(s: Settings) -> psycopg.Connection:
    return psycopg.connect(**s.dw, options="-c timezone=UTC", application_name="sales_pipeline", connect_timeout=15)


@contextmanager
def dw_lock(conn: psycopg.Connection) -> Iterator[None]:
    """Session-level advisory lock: a second pipeline process waits for none, it fails fast instead."""
    got = conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]
    conn.commit()
    if not got:
        raise RuntimeError("Another pipeline step is running against this warehouse right now; try again later.")
    try:
        yield
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        conn.commit()


def ensure_schema(conn: psycopg.Connection) -> None:
    """Create schemas and tables if they do not exist yet. Safe to run before every step."""
    conn.execute((SQL_DIR / "01_warehouse.sql").read_text(encoding="utf-8"))
    conn.commit()


def reset_warehouse(conn: psycopg.Connection) -> None:
    """Drop every pipeline schema (all data!) and create them again, empty."""
    for schema in PIPELINE_SCHEMAS:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    conn.commit()
    ensure_schema(conn)
