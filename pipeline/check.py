"""Check that every connection in .env works. Prints OK / FAILED per database, never a password.

    python -m pipeline.check
"""

from __future__ import annotations

import psycopg

from .config import load_settings, load_values
from .db import connect_source


def _masked(e: Exception, secrets: list[str]) -> str:
    msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    for s in secrets:
        if s:
            msg = msg.replace(s, "***")
    return msg


def main() -> int:
    values = load_values()
    secrets = [values.get("DB_PASSWORD") or "", values.get("DW_PASSWORD") or ""]
    ok = True
    try:
        s = load_settings()
    except SystemExit as e:
        print(f"FAILED  settings: {e}")
        return 1
    try:
        with connect_source(s) as c:
            n = c.execute(f'SELECT count(*) FROM "{s.src_schema}".orders').fetchone()[0]
            ro = c.execute("SHOW default_transaction_read_only").fetchone()[0]
            print(f"OK      source {s.src['host']}:{s.src['port']}/{s.src['dbname']} as {s.src['user']} "
                  f"({n:,} orders, read-only={ro})")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"FAILED  source {s.src['host']}:{s.src['port']}/{s.src['dbname']} as {s.src['user']}: "
              f"{_masked(e, secrets)}")
    for test in (False, True):
        dw = load_settings(test_db=test).dw
        try:
            with psycopg.connect(**dw, connect_timeout=10) as c:
                c.execute("SELECT 1")
            print(f"OK      warehouse {dw['host']}:{dw['port']}/{dw['dbname']} as {dw['user']}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"FAILED  warehouse {dw['host']}:{dw['port']}/{dw['dbname']} as {dw['user']}: {_masked(e, secrets)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
