"""Step 1, extract: copy what arrived in the source into stg.

- orders, payments, customers: rows with loaded_at in (lower bound, interval end]  (incremental)
- products, stores: the whole table                                               (full refresh)
- load_audit: the producer's log rows for the same window                         (for reconciliation)

The lower bound is normally the interval start. Two exceptions, both decided by the watermark:
- no watermark yet (very first run): no lower bound, load everything that arrived up to the end;
- watermark < start (a previous interval never finished): start at the watermark and catch up.
A re-run of a batch reuses the bounds its first attempt recorded, so it copies the same rows again.

Rows move with COPY ... TO STDOUT on the source and COPY ... FROM STDIN on the warehouse: a stream
of text lines, no Python objects per row. The source side runs in one REPEATABLE READ, READ ONLY
transaction, so all tables are read from the same snapshot even while the hourly loader writes.
"""

from __future__ import annotations

from datetime import datetime

import psycopg
from psycopg import IsolationLevel, sql

from . import meta
from .config import FULL_REFRESH_DATASETS, INCREMENTAL_DATASETS
from .context import RunContext
from .db import connect_source

# Column whitelist per table. Anything not listed is never read from the source.
# customers: first_name, last_name, email, phone, gender and birth_date are personal data -> not copied.
SOURCE_COLUMNS: dict[str, list[str]] = {
    "orders": ["order_id", "customer_id", "store_id", "product_id", "quantity", "unit_price", "discount_pct",
               "total_amount", "channel", "status", "ordered_at", "loaded_at"],
    "payments": ["payment_id", "order_id", "payment_method", "amount", "currency", "payment_status", "paid_at",
                 "loaded_at"],
    "customers": ["customer_id", "city", "segment", "created_at", "loaded_at"],
    "products": ["product_id", "sku", "product_name", "category", "brand", "unit_price", "cost_price",
                 "is_active", "loaded_at"],
    "stores": ["store_id", "store_name", "city", "store_type", "opened_date", "loaded_at"],
    "load_audit": ["id", "dag_run_id", "dataset", "window_start", "window_end", "row_count", "rejected_count",
                   "loaded_at"],
}
PERSONAL_COLUMNS = {"first_name", "last_name", "email", "phone", "gender", "birth_date"}
ORDER_BY = {"orders": "order_id", "payments": "payment_id", "customers": "customer_id", "products": "product_id",
            "stores": "store_id", "load_audit": "id"}


def extract_bounds(conn: psycopg.Connection, ctx: RunContext) -> tuple[datetime | None, str]:
    """Lower bound of the arrival window, and why."""
    previous = meta.get_stats(conn, ctx).get("extract")
    if previous:
        lo = previous["from"]
        return (datetime.fromisoformat(lo) if lo else None), "re-run: same bounds as the first attempt"
    wm = meta.get_watermarks(conn)
    if any(d not in wm for d in INCREMENTAL_DATASETS):
        return None, "initial load: no watermark yet, so everything that arrived up to the interval end"
    lowest = min(wm[d] for d in INCREMENTAL_DATASETS)
    if lowest < ctx.start:
        return lowest, f"catch-up: watermark {lowest:%Y-%m-%d %H:%M} is before the interval start"
    return ctx.start, "normal: from the interval start"


def _copy_table(src: psycopg.Connection, dw: psycopg.Connection, ctx: RunContext, table: str,
                lo: datetime | None, incremental: bool) -> None:
    cols = SOURCE_COLUMNS[table]
    assert not PERSONAL_COLUMNS & set(cols), f"personal column in the {table} whitelist"
    where = sql.SQL("")
    if incremental:
        parts = [sql.SQL("loaded_at <= {}").format(sql.Literal(ctx.end))]
        if lo is not None:
            parts.insert(0, sql.SQL("loaded_at > {}").format(sql.Literal(lo)))
        where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(parts)
    copy_out = sql.SQL("COPY (SELECT {batch}, {cols} FROM {src}{where} ORDER BY {key}) TO STDOUT").format(
        batch=sql.Literal(ctx.batch_id),
        cols=sql.SQL(", ").join(map(sql.Identifier, cols)),
        src=sql.Identifier(ctx.settings.src_schema, table),
        where=where,
        key=sql.Identifier(ORDER_BY[table]),
    )
    copy_in = sql.SQL("COPY {dst} (batch_id, {cols}) FROM STDIN").format(
        dst=sql.Identifier("stg", table), cols=sql.SQL(", ").join(map(sql.Identifier, cols))
    )
    # Idempotent: drop this batch's previous copy first (same transaction as the new copy).
    dw.execute(sql.SQL("DELETE FROM {} WHERE batch_id = %s").format(sql.Identifier("stg", table)), (ctx.batch_id,))
    with src.cursor() as scur, dw.cursor() as dcur:
        with scur.copy(copy_out) as out, dcur.copy(copy_in) as into:
            for chunk in out:
                into.write(chunk)


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    lo, reason = extract_bounds(dw, ctx)
    print(f"  extract window: loaded_at in ({lo or '-inf'}, {ctx.end}]  [{reason}]")
    with connect_source(ctx.settings) as src:
        src.isolation_level = IsolationLevel.REPEATABLE_READ
        src.read_only = True
        for table in INCREMENTAL_DATASETS:
            _copy_table(src, dw, ctx, table, lo, incremental=True)
        for table in FULL_REFRESH_DATASETS:
            _copy_table(src, dw, ctx, table, lo, incremental=False)
        _copy_table(src, dw, ctx, "load_audit", lo, incremental=True)
        src.rollback()  # read-only snapshot: nothing to commit

    rows, max_loaded = {}, {}
    for table in (*INCREMENTAL_DATASETS, *FULL_REFRESH_DATASETS, "load_audit"):
        n, mx = dw.execute(
            sql.SQL("SELECT count(*), max(loaded_at) FROM {} WHERE batch_id = %s").format(sql.Identifier("stg", table)),
            (ctx.batch_id,),
        ).fetchone()
        rows[table] = n
        if table in INCREMENTAL_DATASETS:
            max_loaded[table] = mx.isoformat() if mx else None
    late = dw.execute(
        "SELECT count(*) FROM stg.orders WHERE batch_id = %s AND ordered_at < %s", (ctx.batch_id, ctx.start)
    ).fetchone()[0]
    stats = {
        "from": lo.isoformat() if lo else None,
        "to": ctx.end.isoformat(),
        "reason": reason,
        "rows": rows,
        "max_loaded_at": max_loaded,
        "late_orders": late,  # placed before the interval started, arrived inside it
    }
    meta.add_stats(dw, ctx, "extract", stats)
    dw.commit()  # stg copy + stats land together
    return stats
