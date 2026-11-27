"""Read-only connection to the source database, configured from a .env file."""

from __future__ import annotations

from pathlib import Path

import psycopg
from dotenv import dotenv_values


def conninfo_from_env(env_file: str | Path) -> dict:
    """Accepts DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD or the standard PG* names."""
    env_file = Path(env_file)
    if not env_file.exists():
        raise FileNotFoundError(
            f"{env_file} not found. Copy .env.example to .env in the repository root and fill it in."
        )
    v = dotenv_values(env_file)

    def get(*keys, default=None):
        return next((v[k] for k in keys if v.get(k)), default)

    info = {
        "host": get("DB_HOST", "PGHOST"),
        "port": get("DB_PORT", "PGPORT", default="5432"),
        "dbname": get("DB_NAME", "PGDATABASE"),
        "user": get("DB_USER", "PGUSER"),
        "password": get("DB_PASSWORD", "PGPASSWORD"),
    }
    missing = [k for k in ("host", "dbname", "user") if not info[k]]
    if missing:
        raise ValueError(f"{env_file} is missing: {', '.join(missing)}")
    return info


def connect_readonly(env_file: str | Path, app_name: str = "sales_model_comparison") -> psycopg.Connection:
    """The server itself rejects writes in this session (default_transaction_read_only=on)."""
    return psycopg.connect(
        **conninfo_from_env(env_file),
        connect_timeout=15,
        autocommit=True,
        application_name=app_name,
        options="-c default_transaction_read_only=on -c statement_timeout=300000 -c TimeZone=UTC",
    )
