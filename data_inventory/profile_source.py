"""Read-only profile of the `sales` source: daily volumes, load lag, load_audit runs.

Answers: how much data arrives per day, how late it arrives, whether the source
is still being written to, and how the history could be split into 2-3 "days".
No personal columns (names, emails, phones) are read.

Usage:
    .venv\\Scripts\\python.exe experiments\\data_inventory\\profile_source.py --env-file <path to .env>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg

from inspect_source_db import conninfo_from_env

QUERIES = {
    "now_vs_latest_load": """
        SELECT now() AS db_now,
               (SELECT max(loaded_at) FROM sales.orders)   AS orders_last_loaded,
               (SELECT max(ordered_at) FROM sales.orders)  AS orders_last_event,
               (SELECT count(*) FROM sales.orders WHERE loaded_at > now() - interval '24 hours') AS orders_loaded_last_24h
    """,
    "orders_ids": """
        SELECT count(*) AS rows, count(DISTINCT order_id) AS distinct_orders,
               count(DISTINCT (store_id, product_id)) AS store_product_pairs,
               count(DISTINCT store_id) AS stores, count(DISTINCT product_id) AS products,
               count(DISTINCT customer_id) AS customers
        FROM sales.orders
    """,
    "orders_without_payment": """
        SELECT count(*) FROM sales.orders o
        WHERE NOT EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = o.order_id)
    """,
    "status": "SELECT status, count(*) FROM sales.orders GROUP BY 1 ORDER BY 2 DESC",
    "channel": "SELECT channel, count(*) FROM sales.orders GROUP BY 1 ORDER BY 2 DESC",
    "payment_status": "SELECT payment_status, count(*) FROM sales.payments GROUP BY 1 ORDER BY 2 DESC",
    "quantity_stats": """
        SELECT min(quantity), percentile_cont(0.5) WITHIN GROUP (ORDER BY quantity) AS median,
               max(quantity), sum((quantity <= 0)::int) AS non_positive,
               min(total_amount), max(total_amount), sum((total_amount < 0)::int) AS negative_amount
        FROM sales.orders
    """,
    "load_lag_hours": """
        SELECT percentile_cont(ARRAY[0.5, 0.9, 0.99]) WITHIN GROUP
                 (ORDER BY extract(epoch FROM loaded_at - ordered_at) / 3600) AS p50_p90_p99,
               max(extract(epoch FROM loaded_at - ordered_at) / 3600) AS max_h,
               sum((loaded_at::date > ordered_at::date)::int) AS arrived_on_a_later_day
        FROM sales.orders
        WHERE loaded_at >= '2026-10-16'   -- skip the initial backfill
    """,
    "load_audit_by_dataset": """
        SELECT dataset, count(*) AS loads, count(DISTINCT dag_run_id) AS dag_runs,
               count(window_start) AS windowed_loads,
               min(window_start) AS first_window, max(window_end) AS last_window,
               sum(row_count) AS rows_loaded, sum(rejected_count) AS rows_rejected
        FROM sales.load_audit GROUP BY 1 ORDER BY 1
    """,
    "dag_run_id_examples": """
        SELECT dataset, min(dag_run_id) AS first_id, max(dag_run_id) AS last_id
        FROM sales.load_audit GROUP BY 1 ORDER BY 1
    """,
    "load_audit_per_load_day": """
        SELECT loaded_at::date AS load_day, count(*) AS loads,
               min(window_start) AS min_window, max(window_end) AS max_window, sum(row_count) AS rows
        FROM sales.load_audit GROUP BY 1 ORDER BY 1
    """,
    "orders_per_day": """
        SELECT o.d, o.orders, o.qty, o.amount, o.stores, o.products,
               coalesce(p.payments, 0) AS payments, coalesce(c.customers, 0) AS new_customers
        FROM (SELECT ordered_at::date d, count(*) orders, sum(quantity) qty, sum(total_amount) amount,
                     count(DISTINCT store_id) stores, count(DISTINCT product_id) products
              FROM sales.orders GROUP BY 1) o
        LEFT JOIN (SELECT paid_at::date d, count(*) payments FROM sales.payments GROUP BY 1) p USING (d)
        LEFT JOIN (SELECT created_at::date d, count(*) customers FROM sales.customers GROUP BY 1) c USING (d)
        ORDER BY 1
    """,
    "orders_per_hour_of_day": """
        SELECT extract(hour FROM ordered_at)::int AS hour, count(*) FROM sales.orders GROUP BY 1 ORDER BY 1
    """,
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=Path, default=Path.home() / "Downloads" / ".env")
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("profile.json"))
    args = ap.parse_args()

    results = {}
    with psycopg.connect(
        **conninfo_from_env(args.env_file),
        connect_timeout=15,
        autocommit=True,
        application_name="t1_profile",
        options="-c default_transaction_read_only=on -c statement_timeout=180000 -c TimeZone=UTC",
    ) as conn:
        cur = conn.cursor()
        for name, q in QUERIES.items():
            cur.execute(q)
            cols = [d.name for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            results[name] = rows
            print(f"== {name}")
            for r in rows:
                print("   ", {k: (str(v) if v is not None else None) for k, v in r.items()})
            print()

    args.out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"Saved: {args.out}")


if __name__ == "__main__":
    main()
