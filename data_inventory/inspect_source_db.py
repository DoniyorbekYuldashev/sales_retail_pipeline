"""Read-only inventory of a source Postgres database.

Lists schemas, tables, columns, row counts and date ranges, so we can plan
how to split the history into "days" for a simulated pipeline.

Usage:
    .venv\\Scripts\\python.exe experiments\\data_inventory\\inspect_source_db.py --env-file <path to .env>

The .env may use DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD or the standard
PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD names. The password is never printed.

Safety: the session is opened with default_transaction_read_only=on, so the
server itself rejects any INSERT/UPDATE/DELETE/CREATE, even by mistake.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

EXACT_COUNT_LIMIT = 50_000_000  # above this estimate, trust pg_class.reltuples instead of count(*)
DATE_TYPES = ("date", "timestamp without time zone", "timestamp with time zone")


def conninfo_from_env(env_file: Path) -> dict:
    v = dotenv_values(env_file)

    def get(*keys, default=None):
        return next((v[k] for k in keys if v.get(k)), default)

    return {
        "host": get("DB_HOST", "PGHOST"),
        "port": get("DB_PORT", "PGPORT", default="5432"),
        "dbname": get("DB_NAME", "PGDATABASE"),
        "user": get("DB_USER", "PGUSER"),
        "password": get("DB_PASSWORD", "PGPASSWORD"),
    }


RELATIONS_SQL = """
SELECT n.nspname AS schema, c.relname AS name,
       CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned'
                      WHEN 'v' THEN 'view' WHEN 'm' THEN 'matview'
                      WHEN 'f' THEN 'foreign' END AS kind,
       c.reltuples::bigint AS est_rows,
       pg_total_relation_size(c.oid) AS bytes,
       has_table_privilege(c.oid, 'SELECT') AS can_select
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
ORDER BY 1, 2
"""

COLUMNS_SQL = """
SELECT n.nspname, c.relname, a.attname,
       format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.attnum > 0 AND NOT a.attisdropped
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
ORDER BY 1, 2, a.attnum
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=Path, default=Path.home() / "Downloads" / ".env")
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("inventory.json"))
    args = ap.parse_args()

    ci = conninfo_from_env(args.env_file)
    with psycopg.connect(
        **ci,
        connect_timeout=15,
        autocommit=True,
        application_name="t1_inventory",
        options="-c default_transaction_read_only=on -c statement_timeout=180000",
    ) as conn:
        cur = conn.cursor()
        cur.execute("SELECT version(), current_user, current_database(), current_setting('default_transaction_read_only')")
        version, user, db, ro = cur.fetchone()
        print(f"Connected: db={db} user={user} read_only={ro}")
        print(f"Server: {version.split(',')[0]}\n")

        cur.execute(RELATIONS_SQL)
        rels = [dict(zip([d.name for d in cur.description], r)) for r in cur.fetchall()]

        cur.execute(COLUMNS_SQL)
        cols: dict[tuple[str, str], list[dict]] = {}
        for schema, name, col, typ, notnull in cur.fetchall():
            cols.setdefault((schema, name), []).append({"name": col, "type": typ, "not_null": notnull})

        for rel in rels:
            key = (rel["schema"], rel["name"])
            rel["columns"] = cols.get(key, [])
            ident = sql.Identifier(*key)
            rel["exact_rows"] = None
            rel["date_ranges"] = {}
            if not rel["can_select"]:
                continue
            if rel["est_rows"] is not None and rel["est_rows"] > EXACT_COUNT_LIMIT:
                continue
            t0 = time.perf_counter()
            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(ident))
            rel["exact_rows"] = cur.fetchone()[0]
            rel["count_seconds"] = round(time.perf_counter() - t0, 2)
            for c in rel["columns"]:
                if c["type"] in DATE_TYPES:
                    cur.execute(
                        sql.SQL("SELECT min({c}), max({c}), count(DISTINCT {c}::date), count(*) - count({c}) FROM {t}").format(
                            c=sql.Identifier(c["name"]), t=ident
                        )
                    )
                    mn, mx, nd, nulls = cur.fetchone()
                    rel["date_ranges"][c["name"]] = {
                        "min": str(mn), "max": str(mx), "distinct_days": nd, "nulls": nulls,
                    }

    # ---- human-readable summary -------------------------------------------------
    for rel in rels:
        rows = rel["exact_rows"] if rel["exact_rows"] is not None else f"~{rel['est_rows']} (estimate)"
        size_mb = rel["bytes"] / 1_048_576 if rel["bytes"] else 0
        access = "" if rel["can_select"] else "  [NO SELECT PRIVILEGE]"
        print(f"{rel['schema']}.{rel['name']} ({rel['kind']}): rows={rows}, size={size_mb:.1f} MB{access}")
        for c in rel["columns"]:
            print(f"    {c['name']:<28} {c['type']}{' NOT NULL' if c['not_null'] else ''}")
        for col, r in rel["date_ranges"].items():
            print(f"    -> {col}: {r['min']} .. {r['max']}  ({r['distinct_days']} distinct days, {r['nulls']} nulls)")
        print()

    args.out.write_text(json.dumps(rels, indent=2, default=str), encoding="utf-8")
    print(f"Saved: {args.out}")


if __name__ == "__main__":
    main()
