"""meta layer: watermarks and the run log.

Watermark = bookmark "everything with loaded_at <= loaded_until is in". It moves forward only at the very
end of a successful run (step `finish`), never backwards, so a failed or repeated run cannot skip rows.

Run log = one row per batch. A retry updates the same row (attempts + 1) and records which step failed.
"""

from __future__ import annotations

import json
from datetime import datetime

import psycopg

from .config import INCREMENTAL_DATASETS
from .context import RunContext


def get_watermarks(conn: psycopg.Connection) -> dict[str, datetime]:
    rows = conn.execute("SELECT dataset, loaded_until FROM meta.watermarks").fetchall()
    return {d: ts for d, ts in rows}


def knowledge_end(conn: psycopg.Connection, ctx: RunContext) -> datetime:
    """How far the warehouse knows the source: the later of this interval's end and the watermark.

    Normally this is ctx.end. When an older interval is re-run after newer ones, the warehouse already
    holds newer rows, and the mart must keep covering them.
    """
    wm = get_watermarks(conn)
    return max([ctx.end, *wm.values()])


def start_step(conn: psycopg.Connection, ctx: RunContext, step: str) -> None:
    """Mark the batch as running this step. The first step of an attempt (extract) counts an attempt."""
    conn.execute(
        """
        INSERT INTO meta.run_log (batch_id, interval_start, interval_end, run_id, status, current_step,
                                  attempts, started_at)
        VALUES (%(b)s, %(s)s, %(e)s, %(r)s, 'running', %(step)s, 1, now())
        ON CONFLICT (batch_id) DO UPDATE SET
            run_id       = EXCLUDED.run_id,
            status       = 'running',
            current_step = EXCLUDED.current_step,
            error        = NULL,
            finished_at  = NULL,
            attempts     = meta.run_log.attempts + CASE WHEN %(step)s = 'extract' THEN 1 ELSE 0 END,
            started_at   = CASE WHEN %(step)s = 'extract' THEN now() ELSE meta.run_log.started_at END
        """,
        {"b": ctx.batch_id, "s": ctx.start, "e": ctx.end, "r": ctx.run_id, "step": step},
    )
    conn.commit()


def add_stats(conn: psycopg.Connection, ctx: RunContext, step: str, stats: dict) -> None:
    conn.execute(
        "UPDATE meta.run_log SET stats = stats || jsonb_build_object(%s::text, %s::jsonb) WHERE batch_id = %s",
        (step, json.dumps(stats, default=str), ctx.batch_id),
    )


def get_stats(conn: psycopg.Connection, ctx: RunContext) -> dict:
    row = conn.execute("SELECT stats FROM meta.run_log WHERE batch_id = %s", (ctx.batch_id,)).fetchone()
    return row[0] if row else {}


def fail_step(conn: psycopg.Connection, ctx: RunContext, step: str, error: str) -> None:
    conn.rollback()  # drop whatever the failed step left half-done in its transaction
    conn.execute(
        "UPDATE meta.run_log SET status = 'failed', current_step = %s, error = %s, finished_at = now() "
        "WHERE batch_id = %s",
        (step, error[:4000], ctx.batch_id),
    )
    conn.commit()


def finish(conn: psycopg.Connection, ctx: RunContext) -> dict:
    """Last step: move the watermarks to the interval end and mark the run successful (one transaction)."""
    extract = get_stats(conn, ctx).get("extract")
    if not extract:
        raise RuntimeError("finish: this batch has no extract stats; run the earlier steps first")
    moved = {}
    for dataset in INCREMENTAL_DATASETS:
        max_seen = extract["max_loaded_at"].get(dataset)
        row = conn.execute(
            """
            INSERT INTO meta.watermarks AS w (dataset, loaded_until, max_loaded_at, batch_id)
            VALUES (%(d)s, %(end)s, %(max)s, %(b)s)
            ON CONFLICT (dataset) DO UPDATE SET
                -- GREATEST: re-running an old interval must never move the bookmark back
                loaded_until  = GREATEST(w.loaded_until, EXCLUDED.loaded_until),
                max_loaded_at = GREATEST(w.max_loaded_at, EXCLUDED.max_loaded_at),
                batch_id      = CASE WHEN EXCLUDED.loaded_until >= w.loaded_until
                                     THEN EXCLUDED.batch_id ELSE w.batch_id END
            RETURNING loaded_until
            """,
            {"d": dataset, "end": ctx.end, "max": max_seen, "b": ctx.batch_id},
        ).fetchone()
        moved[dataset] = row[0].isoformat()
    add_stats(conn, ctx, "finish", {"watermarks": moved})
    conn.execute(
        "UPDATE meta.run_log SET status = 'success', current_step = NULL, finished_at = now() WHERE batch_id = %s",
        (ctx.batch_id,),
    )
    conn.commit()
    return {"watermarks": moved}
