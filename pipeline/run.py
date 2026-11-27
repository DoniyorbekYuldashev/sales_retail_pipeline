"""Command line: run the pipeline for one interval (one "data interval"), or replay all three parts.

    python -m pipeline.run --start 2026-11-09 --end 2026-11-16          # one interval, all steps
    python -m pipeline.run --part day1                                  # same, by name
    python -m pipeline.run --part day1 --steps extract,validate         # only some steps (Airflow does this)
    python -m pipeline.run --replay                                     # initial, day 1, day 2 in order
    python -m pipeline.run --reset --yes                                # drop all pipeline data, start empty

Steps, in order:  extract -> validate -> load_core -> build_mart -> score -> train_forecast -> finish
Each step reads its input from the warehouse (not from memory), so steps can run as separate processes,
which is exactly what the Airflow DAG does: one task per step, same command.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from typing import Callable

import psycopg

from . import core, extract, mart, meta, score, train, validate
from .config import REPLAY_PARTS, Settings, load_settings
from .context import RunContext, parse_ts
from .db import connect_dw, dw_lock, ensure_schema, reset_warehouse

STEPS: dict[str, Callable[[psycopg.Connection, RunContext], dict]] = {
    "extract": extract.run,
    "validate": validate.run,
    "load_core": core.run,
    "build_mart": mart.run,
    "score": score.run,
    "train_forecast": train.run,
    "finish": meta.finish,
}
PART_NAMES = {name.replace(" ", ""): (start, end) for name, start, end in REPLAY_PARTS}


def run_interval(settings: Settings, start: datetime, end: datetime, run_id: str | None = None,
                 steps: list[str] | None = None) -> RunContext:
    ctx = RunContext(settings, start, end, run_id or f"cli__{end.isoformat()}")
    steps = steps or list(STEPS)
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        raise SystemExit(f"unknown step(s) {unknown}; choose from {list(STEPS)}")
    print(f"== batch {ctx.batch_id}  interval [{start:%Y-%m-%d %H:%M}, {end:%Y-%m-%d %H:%M}) UTC  "
          f"origin {ctx.origin_date}  run_id {ctx.run_id}")
    with connect_dw(settings) as dw, dw_lock(dw):
        ensure_schema(dw)
        for step in steps:
            meta.start_step(dw, ctx, step)
            t0 = time.perf_counter()
            print(f"-> {step}")
            try:
                STEPS[step](dw, ctx)
            except BaseException as e:
                meta.fail_step(dw, ctx, step, f"{type(e).__name__}: {e}")
                print(f"!! {step} failed after {time.perf_counter() - t0:.1f}s; batch marked failed", file=sys.stderr)
                raise
            print(f"   {step} done in {time.perf_counter() - t0:.1f}s")
    return ctx


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m pipeline.run", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", help="interval start, e.g. 2026-11-09 or 2026-11-09T00:00:00+00:00 (UTC)")
    ap.add_argument("--end", help="interval end (exclusive)")
    ap.add_argument("--part", choices=sorted(PART_NAMES), help="one of the replay parts instead of --start/--end")
    ap.add_argument("--replay", action="store_true", help="run initial, day 1 and day 2 in order (the backfill)")
    ap.add_argument("--steps", help=f"comma-separated subset of: {','.join(STEPS)}")
    ap.add_argument("--run-id", help="id of this run (Airflow passes its own); default cli__<end>")
    ap.add_argument("--reset", action="store_true", help="DROP all pipeline schemas and recreate them empty")
    ap.add_argument("--yes", action="store_true", help="confirm --reset")
    ap.add_argument("--env-file", help="path to the .env file (default: project .env)")
    args = ap.parse_args(argv)
    # Windows consoles default to cp1252; MLflow prints emoji. UTF-8 output avoids UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    settings = load_settings(args.env_file)
    if args.reset:
        if not args.yes:
            raise SystemExit("--reset deletes every table in stg, core, mart, ml and meta; add --yes to confirm")
        with connect_dw(settings) as dw, dw_lock(dw):
            reset_warehouse(dw)
        print(f"warehouse {settings.dw['dbname']} reset: schemas recreated empty")
        if not (args.replay or args.part or args.start):
            return 0

    steps = args.steps.split(",") if args.steps else None
    if args.replay:
        intervals = [(parse_ts(s), parse_ts(e)) for _, s, e in REPLAY_PARTS]
    elif args.part:
        s, e = PART_NAMES[args.part]
        intervals = [(parse_ts(s), parse_ts(e))]
    elif args.start and args.end:
        intervals = [(parse_ts(args.start), parse_ts(args.end))]
    else:
        ap.error("give --start and --end, or --part, or --replay")

    try:
        for start, end in intervals:
            run_interval(settings, start, end, args.run_id, steps)
    except validate.ValidationError as e:
        print(f"\nRUN STOPPED: {e}", file=sys.stderr)
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
