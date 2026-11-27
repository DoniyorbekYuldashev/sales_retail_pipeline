"""Row counts for candidate 3-part splits of the `sales` history (read-only).

Each part stands in for one "day" of new data arriving in a simulated pipeline.
Counts are shown two ways:
  * by business time (ordered_at / paid_at / created_at): when it happened
  * by arrival time (loaded_at): when the source received it. Splitting by
    arrival is the realistic replay, because late rows then show up in a
    later part, exactly as they would in production.

Usage:
    .venv\\Scripts\\python.exe experiments\\data_inventory\\split_counts.py --env-file <path to .env>
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg

from inspect_source_db import conninfo_from_env

# Boundaries are UTC midnights; a part is [start, end).
OPTIONS = {
    "A: history + 2 weekly increments": [
        ("Part 1 (initial load)", "2026-10-12", "2026-11-09"),
        ("Part 2 (day 1)", "2026-11-09", "2026-11-16"),
        ("Part 3 (day 2)", "2026-11-16", "2026-11-23"),
        ("left over (live)", "2026-11-23", "2026-11-27"),
    ],
    "B: three equal 2-week parts": [
        ("Part 1 (initial load)", "2026-10-12", "2026-10-26"),
        ("Part 2 (day 1)", "2026-10-26", "2026-11-09"),
        ("Part 3 (day 2)", "2026-11-09", "2026-11-23"),
        ("left over (live)", "2026-11-23", "2026-11-27"),
    ],
}

TABLES = [("orders", "ordered_at"), ("payments", "paid_at"), ("customers", "created_at")]

PART_SQL = """
SELECT
  (SELECT count(*) FROM sales.{t} WHERE {e} >= %(s)s AND {e} < %(e)s)                       AS by_event,
  (SELECT count(*) FROM sales.{t} WHERE loaded_at >= %(s)s AND loaded_at < %(e)s)           AS by_arrival,
  (SELECT count(*) FROM sales.{t} WHERE loaded_at >= %(s)s AND loaded_at < %(e)s AND {e} < %(s)s) AS late_rows
"""

EXTRA = {
    "quantity range": "SELECT min(quantity) AS qty_min, max(quantity) AS qty_max, avg(quantity)::numeric(6,2) AS qty_avg FROM sales.orders",
    "store types": "SELECT store_type, count(*) FROM sales.stores GROUP BY 1 ORDER BY 2 DESC",
    "store cities": "SELECT city, count(*) FROM sales.stores GROUP BY 1 ORDER BY 2 DESC",
    "product categories": "SELECT category, count(*), sum(is_active::int) AS active FROM sales.products GROUP BY 1 ORDER BY 2 DESC",
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=Path, default=Path.home() / "Downloads" / ".env")
    args = ap.parse_args()

    with psycopg.connect(
        **conninfo_from_env(args.env_file),
        connect_timeout=15,
        autocommit=True,
        application_name="t1_split_counts",
        options="-c default_transaction_read_only=on -c statement_timeout=180000 -c TimeZone=UTC",
    ) as conn:
        cur = conn.cursor()
        for opt, parts in OPTIONS.items():
            print(f"=== Option {opt}")
            print(f"{'part':<24}{'dates (UTC, end excl.)':<26}" + "".join(f"{t:>28}" for t, _ in TABLES))
            print(" " * 50 + "".join(f"{'event / arrival / late':>28}" for _ in TABLES))
            for label, s, e in parts:
                cells = []
                for t, ev in TABLES:
                    cur.execute(PART_SQL.format(t=t, e=ev), {"s": s, "e": e})
                    by_event, by_arrival, late = cur.fetchone()
                    cells.append(f"{by_event} / {by_arrival} / {late}")
                print(f"{label:<24}{s + ' .. ' + e:<26}" + "".join(f"{c:>28}" for c in cells))
            print()
        for name, q in EXTRA.items():
            cur.execute(q)
            cols = [d.name for d in cur.description]
            print(f"== {name}: " + "; ".join(str(dict(zip(cols, r))) for r in cur.fetchall()))


if __name__ == "__main__":
    main()
