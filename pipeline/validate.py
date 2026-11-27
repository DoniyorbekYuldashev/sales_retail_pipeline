"""Step 2, validate: check the stg batch before anything reaches core.

Each check is one query that COUNTS BAD ROWS in this batch. All checks run (so the log shows every
problem at once), then the run stops if any count is above zero. Nothing has touched core yet, so a
failed batch leaves the clean layers exactly as they were; the stg copy stays for debugging.
"""

from __future__ import annotations

import psycopg

from . import meta
from .config import INCREMENTAL_DATASETS
from .context import RunContext


class ValidationError(RuntimeError):
    pass


CHECKS: dict[str, str] = {
    # --- keys are unique inside the batch -----------------------------------------------------------
    "orders: duplicate order_id": """
        SELECT count(*) FROM (SELECT order_id FROM stg.orders WHERE batch_id = %(b)s
                              GROUP BY order_id HAVING count(*) > 1) d""",
    "payments: duplicate payment_id": """
        SELECT count(*) FROM (SELECT payment_id FROM stg.payments WHERE batch_id = %(b)s
                              GROUP BY payment_id HAVING count(*) > 1) d""",
    "customers: duplicate customer_id": """
        SELECT count(*) FROM (SELECT customer_id FROM stg.customers WHERE batch_id = %(b)s
                              GROUP BY customer_id HAVING count(*) > 1) d""",
    "products: duplicate product_id": """
        SELECT count(*) FROM (SELECT product_id FROM stg.products WHERE batch_id = %(b)s
                              GROUP BY product_id HAVING count(*) > 1) d""",
    "stores: duplicate store_id": """
        SELECT count(*) FROM (SELECT store_id FROM stg.stores WHERE batch_id = %(b)s
                              GROUP BY store_id HAVING count(*) > 1) d""",
    # --- values in range ----------------------------------------------------------------------------
    "orders: quantity not in 1..5": """
        SELECT count(*) FROM stg.orders WHERE batch_id = %(b)s
          AND (quantity IS NULL OR quantity NOT BETWEEN 1 AND 5)""",
    "orders: negative or missing amount": """
        SELECT count(*) FROM stg.orders WHERE batch_id = %(b)s
          AND (unit_price IS NULL OR unit_price < 0 OR total_amount IS NULL OR total_amount < 0
               OR discount_pct IS NULL OR discount_pct NOT BETWEEN 0 AND 100)""",
    "orders: unknown status": """
        SELECT count(*) FROM stg.orders WHERE batch_id = %(b)s
          AND lower(btrim(status)) NOT IN ('completed', 'cancelled', 'returned')""",
    "orders: missing ordered_at": """
        SELECT count(*) FROM stg.orders WHERE batch_id = %(b)s AND ordered_at IS NULL""",
    "payments: negative or missing amount": """
        SELECT count(*) FROM stg.payments WHERE batch_id = %(b)s AND (amount IS NULL OR amount < 0)""",
    # --- foreign keys: every reference points to something that exists -------------------------------
    "orders: store_id not in stores": """
        SELECT count(*) FROM stg.orders o WHERE o.batch_id = %(b)s
          AND NOT EXISTS (SELECT 1 FROM stg.stores s WHERE s.batch_id = %(b)s AND s.store_id = o.store_id)""",
    "orders: product_id not in products": """
        SELECT count(*) FROM stg.orders o WHERE o.batch_id = %(b)s
          AND NOT EXISTS (SELECT 1 FROM stg.products p WHERE p.batch_id = %(b)s AND p.product_id = o.product_id)""",
    "payments: order_id not in orders": """
        SELECT count(*) FROM stg.payments p WHERE p.batch_id = %(b)s
          AND NOT EXISTS (SELECT 1 FROM stg.orders o WHERE o.batch_id = %(b)s AND o.order_id = p.order_id)
          AND NOT EXISTS (SELECT 1 FROM core.orders o WHERE o.order_id = p.order_id)""",
    # --- reference tables are not empty (a full refresh that returned nothing is an error) ------------
    "stores: empty full refresh": "SELECT (count(*) = 0)::int FROM stg.stores WHERE batch_id = %(b)s",
    "products: empty full refresh": "SELECT (count(*) = 0)::int FROM stg.products WHERE batch_id = %(b)s",
}

# Reconciliation: rows we copied vs rows the producer says it loaded in the same arrival window.
RECONCILE_SQL = """
    SELECT (SELECT count(*) FROM stg.{t} WHERE batch_id = %(b)s) AS copied,
           (SELECT coalesce(sum(row_count), 0) FROM stg.load_audit
             WHERE batch_id = %(b)s AND dataset = %(t)s) AS audited
"""


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    results: dict[str, int] = {}
    for name, query in CHECKS.items():
        results[name] = dw.execute(query, {"b": ctx.batch_id}).fetchone()[0]
    reconcile = {}
    for table in INCREMENTAL_DATASETS:
        copied, audited = dw.execute(RECONCILE_SQL.format(t=table), {"b": ctx.batch_id, "t": table}).fetchone()
        reconcile[table] = {"copied": copied, "load_audit": int(audited)}
        results[f"{table}: count differs from load_audit"] = abs(copied - int(audited))

    failed = {k: v for k, v in results.items() if v}
    meta.add_stats(dw, ctx, "validate", {"failed": failed, "reconcile": reconcile, "checks_run": len(results)})
    dw.commit()
    if failed:
        lines = "\n".join(f"  - {k}: {v}" for k, v in failed.items())
        raise ValidationError(f"{len(failed)} validation check(s) failed for batch {ctx.batch_id}:\n{lines}")
    print(f"  {len(results)} checks passed; reconcile: " +
          ", ".join(f"{t} {r['copied']}={r['load_audit']}" for t, r in reconcile.items()))
    return {"checks_passed": len(results), "reconcile": reconcile}
