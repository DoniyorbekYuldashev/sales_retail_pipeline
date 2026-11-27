"""Export a frozen snapshot of the source data to parquet (read-only, no personal data).

    python -m mc.export_data                      # uses ../.env and config.yaml
    python -m mc.export_data --env-file /path/.env --cutoff "2026-11-27 00:00:00"

Only rows with loaded_at < cutoff are exported, so the snapshot does not change while
the source keeps receiving new data every hour. Customer columns are not exported.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .config import REPO_DIR, load_config
from .db import connect_readonly

QUERIES = {
    "orders": (
        """
        SELECT order_id, store_id, product_id, quantity, unit_price, discount_pct, total_amount,
               channel, status, ordered_at, loaded_at
        FROM sales.orders
        WHERE loaded_at < %(cutoff)s
        ORDER BY ordered_at
        """,
        ["unit_price", "discount_pct", "total_amount"],
    ),
    "products": (
        "SELECT product_id, sku, category, brand, unit_price, cost_price, is_active FROM sales.products",
        ["unit_price", "cost_price"],
    ),
    "stores": ("SELECT store_id, city, store_type, opened_date FROM sales.stores", []),
}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--env-file", default=str(REPO_DIR / ".env"))
    ap.add_argument("--cutoff", default=None, help="UTC timestamp; default: snapshot_cutoff_utc from config")
    args = ap.parse_args(argv)

    cfg, base = load_config(args.config)
    cutoff = pd.Timestamp(args.cutoff or cfg["snapshot_cutoff_utc"], tz="UTC")
    out_dir = base / cfg["data_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)

    counts = {}
    with connect_readonly(args.env_file) as conn:
        cur = conn.cursor()
        for name, (sql, numeric_cols) in QUERIES.items():
            cur.execute(sql, {"cutoff": cutoff.to_pydatetime()})
            cols = [d.name for d in cur.description]
            df = pd.DataFrame(cur.fetchall(), columns=cols)
            for c in numeric_cols:
                df[c] = df[c].astype("float64")
            if name == "stores":
                df["opened_date"] = pd.to_datetime(df["opened_date"])
            df.to_parquet(out_dir / f"{name}.parquet", index=False)
            counts[name] = len(df)
            print(f"{name}: {len(df):,} rows -> {out_dir / (name + '.parquet')}")

    meta = {
        "cutoff_utc": str(cutoff),
        "exported_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": counts,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
