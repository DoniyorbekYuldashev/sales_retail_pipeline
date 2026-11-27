"""Print the state of the warehouse: watermarks, run log, row counts per table, forecast accuracy.

    python -m pipeline.status            # human-readable
    python -m pipeline.status --counts   # only "table rows" lines (easy to diff before/after a re-run)
"""

from __future__ import annotations

import argparse

from .config import load_settings
from .db import PIPELINE_SCHEMAS, connect_dw


def table_counts(conn) -> dict[str, int]:
    tables = conn.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_schema = ANY(%s) AND table_type = 'BASE TABLE' ORDER BY 1, 2",
        (list(PIPELINE_SCHEMAS),),
    ).fetchall()
    return {f"{s}.{t}": conn.execute(f'SELECT count(*) FROM "{s}"."{t}"').fetchone()[0] for s, t in tables}


def table_checksums(conn) -> dict[str, tuple[int, str]]:
    """(row count, md5 of all rows in a fixed order) per table: equal checksums = identical content.

    meta.run_log is left out on purpose: it records when and how often a batch ran, which a re-run
    is supposed to change.
    """
    out = {}
    for name in table_counts(conn):
        if name == "meta.run_log":
            continue
        s, t = name.split(".")
        out[name] = conn.execute(
            f'SELECT count(*), coalesce(md5(string_agg(x::text, E\'\\n\' ORDER BY x::text)), \'-\') '
            f'FROM "{s}"."{t}" x'
        ).fetchone()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m pipeline.status")
    ap.add_argument("--counts", action="store_true", help="only row counts per table")
    ap.add_argument("--checksums", action="store_true", help="row count + content md5 per table")
    ap.add_argument("--env-file")
    args = ap.parse_args(argv)
    with connect_dw(load_settings(args.env_file)) as conn:
        counts = table_counts(conn)
        if args.counts:
            for k, v in counts.items():
                print(f"{k:28s} {v}")
            return 0
        if args.checksums:
            for k, (n, md5) in table_checksums(conn).items():
                print(f"{k:28s} {n:>8}  {md5}")
            return 0
        print("== watermarks (rows with loaded_at <= loaded_until are in)")
        for d, until, mx, b in conn.execute(
            "SELECT dataset, loaded_until, max_loaded_at, batch_id FROM meta.watermarks ORDER BY 1"
        ):
            print(f"  {d:10s} loaded_until {until:%Y-%m-%d %H:%M}  newest row {mx:%Y-%m-%d %H:%M}  by {b}")
        print("\n== run log")
        for row in conn.execute(
            "SELECT batch_id, status, attempts, coalesce(current_step, ''), run_id, "
            "stats->'extract'->'rows'->>'orders', stats->'extract'->>'late_orders', "
            "round(extract(epoch FROM finished_at - started_at)) FROM meta.run_log ORDER BY interval_start"
        ):
            b, st, att, step, rid, n, late, secs = row
            print(f"  {b}  {st:8s} attempts {att}  orders {n or '-':>6}  late {late or '-':>4}  "
                  f"{secs or '-'}s  {step}  {rid}")
        print("\n== table rows")
        for k, v in counts.items():
            print(f"  {k:28s} {v:>8}")
        print("\n== forecast accuracy (scope ALL; lower WAPE is better)")
        rows = conn.execute(
            "SELECT a.origin_date, a.wape, a.bias, a.wape_naive, a.sum_actual, a.sum_forecast "
            "FROM ml.forecast_accuracy a WHERE scope = 'ALL' ORDER BY 1"
        ).fetchall()
        if not rows:
            print("  (none yet: a forecast is scored by the run after the one that made it)")
        for o, w, b, n, a, f in rows:
            print(f"  origin {o}: WAPE {w:.3f}  bias {b:+.3f}  naive WAPE {n:.3f}  "
                  f"actual {a:.0f} vs forecast {f:.0f} units")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
