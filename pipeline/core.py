"""Step 3, load core: upsert the validated stg batch into the clean tables.

INSERT ... ON CONFLICT (primary key) DO UPDATE = "upsert":
- a new key is inserted;
- a key we already have is updated in place, so a re-sent row never becomes a duplicate.
The update only happens when the incoming copy is at least as new (loaded_at >=), so re-running an
OLD batch can never overwrite a newer version of the same row.

`RETURNING (xmax = 0)` is a small Postgres trick: xmax is 0 for a freshly inserted row version, so it
tells us how many rows were inserted vs updated.

Status handling: lower(btrim(status)), and core.orders has a CHECK constraint that only allows
completed / cancelled / returned. business_date is a generated column (Tashkent local date).
All five tables load in ONE transaction: core is never half-updated.
"""

from __future__ import annotations

import psycopg

from . import meta
from .context import RunContext

UPSERTS: dict[str, str] = {
    "stores": """
        INSERT INTO core.stores AS t (store_id, store_name, city, store_type, opened_date, loaded_at, batch_id)
        SELECT store_id, store_name, city, store_type, opened_date, loaded_at, batch_id
        FROM stg.stores WHERE batch_id = %(b)s
        ON CONFLICT (store_id) DO UPDATE SET
            store_name = EXCLUDED.store_name, city = EXCLUDED.city, store_type = EXCLUDED.store_type,
            opened_date = EXCLUDED.opened_date, loaded_at = EXCLUDED.loaded_at, batch_id = EXCLUDED.batch_id
        WHERE t.loaded_at <= EXCLUDED.loaded_at
          -- full refresh: touch the row only if something really changed, so batch_id keeps pointing
          -- at the batch that last changed it (and a re-run leaves the table byte-for-byte the same)
          AND (t.store_name, t.city, t.store_type, t.opened_date)
              IS DISTINCT FROM (EXCLUDED.store_name, EXCLUDED.city, EXCLUDED.store_type, EXCLUDED.opened_date)
        RETURNING (xmax = 0) AS inserted""",
    "products": """
        INSERT INTO core.products AS t (product_id, sku, product_name, category, brand, unit_price, cost_price,
                                        is_active, loaded_at, batch_id)
        SELECT product_id, sku, product_name, category, brand, unit_price, cost_price, is_active, loaded_at, batch_id
        FROM stg.products WHERE batch_id = %(b)s
        ON CONFLICT (product_id) DO UPDATE SET
            sku = EXCLUDED.sku, product_name = EXCLUDED.product_name, category = EXCLUDED.category,
            brand = EXCLUDED.brand, unit_price = EXCLUDED.unit_price, cost_price = EXCLUDED.cost_price,
            is_active = EXCLUDED.is_active, loaded_at = EXCLUDED.loaded_at, batch_id = EXCLUDED.batch_id
        WHERE t.loaded_at <= EXCLUDED.loaded_at
          AND (t.sku, t.product_name, t.category, t.brand, t.unit_price, t.cost_price, t.is_active)
              IS DISTINCT FROM (EXCLUDED.sku, EXCLUDED.product_name, EXCLUDED.category, EXCLUDED.brand,
                                EXCLUDED.unit_price, EXCLUDED.cost_price, EXCLUDED.is_active)
        RETURNING (xmax = 0) AS inserted""",
    "customers": """
        INSERT INTO core.customers AS t (customer_id, city, segment, created_at, loaded_at, batch_id)
        SELECT customer_id, city, segment, created_at, loaded_at, batch_id
        FROM stg.customers WHERE batch_id = %(b)s
        ON CONFLICT (customer_id) DO UPDATE SET
            city = EXCLUDED.city, segment = EXCLUDED.segment, created_at = EXCLUDED.created_at,
            loaded_at = EXCLUDED.loaded_at, batch_id = EXCLUDED.batch_id
        WHERE t.loaded_at <= EXCLUDED.loaded_at
        RETURNING (xmax = 0) AS inserted""",
    "orders": """
        INSERT INTO core.orders AS t (order_id, customer_id, store_id, product_id, quantity, unit_price,
                                      discount_pct, total_amount, channel, status, ordered_at, loaded_at, batch_id)
        SELECT order_id, customer_id, store_id, product_id, quantity, unit_price, discount_pct, total_amount,
               lower(btrim(channel)), lower(btrim(status)), ordered_at, loaded_at, batch_id
        FROM stg.orders WHERE batch_id = %(b)s
        ON CONFLICT (order_id) DO UPDATE SET
            customer_id = EXCLUDED.customer_id, store_id = EXCLUDED.store_id, product_id = EXCLUDED.product_id,
            quantity = EXCLUDED.quantity, unit_price = EXCLUDED.unit_price, discount_pct = EXCLUDED.discount_pct,
            total_amount = EXCLUDED.total_amount, channel = EXCLUDED.channel, status = EXCLUDED.status,
            ordered_at = EXCLUDED.ordered_at, loaded_at = EXCLUDED.loaded_at, batch_id = EXCLUDED.batch_id
        WHERE t.loaded_at <= EXCLUDED.loaded_at
        RETURNING (xmax = 0) AS inserted""",
    "payments": """
        INSERT INTO core.payments AS t (payment_id, order_id, payment_method, amount, currency, payment_status,
                                        paid_at, loaded_at, batch_id)
        SELECT payment_id, order_id, lower(btrim(payment_method)), amount, upper(btrim(currency)),
               lower(btrim(payment_status)), paid_at, loaded_at, batch_id
        FROM stg.payments WHERE batch_id = %(b)s
        ON CONFLICT (payment_id) DO UPDATE SET
            order_id = EXCLUDED.order_id, payment_method = EXCLUDED.payment_method, amount = EXCLUDED.amount,
            currency = EXCLUDED.currency, payment_status = EXCLUDED.payment_status, paid_at = EXCLUDED.paid_at,
            loaded_at = EXCLUDED.loaded_at, batch_id = EXCLUDED.batch_id
        WHERE t.loaded_at <= EXCLUDED.loaded_at
        RETURNING (xmax = 0) AS inserted""",
}


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    stats = {}
    for table, query in UPSERTS.items():  # parents before children: stores, products -> orders -> payments
        flags = [r[0] for r in dw.execute(query, {"b": ctx.batch_id}).fetchall()]
        inserted = sum(flags)
        stats[table] = {"inserted": inserted, "updated": len(flags) - inserted}
    stats["status_mix"] = dict(dw.execute(
        "SELECT status, count(*) FROM core.orders WHERE batch_id = %s GROUP BY 1 ORDER BY 1", (ctx.batch_id,)
    ).fetchall())
    meta.add_stats(dw, ctx, "load_core", stats)
    dw.commit()
    print("  " + ", ".join(f"{t} +{s['inserted']} new / {s['updated']} updated"
                           for t, s in stats.items() if t != "status_mix"))
    return stats
