"""Settings: where the databases are, and the fixed rules of the pipeline.

Values come from the project `.env` file; a real environment variable with the same name wins.
That is how the Airflow container reuses the same `.env` but points DW_HOST at host.docker.internal.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = PROJECT_ROOT / "sql"

# ---- fixed business rules (decided in docs/source_findings.md) -------------------------------------
BUSINESS_TZ = "Asia/Tashkent"  # business day = local date in Uzbekistan (UTC+5, no daylight saving)
HORIZON_DAYS = 7  # forecast the 7 business days after the last complete day
INCREMENTAL_DATASETS = ("orders", "payments", "customers")  # loaded by watermark on `loaded_at`
FULL_REFRESH_DATASETS = ("products", "stores")  # small reference tables, reloaded whole every run

# The source is live (an hourly loader keeps writing). The replay is frozen at this cutoff, so a run
# whose interval ends after it is refused: results would change with every re-run.
DEFAULT_REPLAY_CUTOFF = "2026-11-27T00:00:00+00:00"

# The three replay parts ("split A", by arrival time). Running them in order is the backfill.
REPLAY_PARTS = (
    ("initial", "2026-10-12T00:00:00+00:00", "2026-11-09T00:00:00+00:00"),
    ("day 1", "2026-11-09T00:00:00+00:00", "2026-11-16T00:00:00+00:00"),
    ("day 2", "2026-11-16T00:00:00+00:00", "2026-11-23T00:00:00+00:00"),
)

# ---- model ---------------------------------------------------------------------------------------
# One global LightGBM model for all 150 store x category series. Tweedie loss fits counts with many
# small values and some zeros. Values borrowed from model_comparison/ (best_iteration ~55-120 at lr 0.08).
LGBM_PARAMS = {
    "objective": "tweedie",
    "tweedie_variance_power": 1.3,
    "learning_rate": 0.05,
    "num_leaves": 31,
    "min_data_in_leaf": 50,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "seed": 42,
    "deterministic": True,  # same data + same params -> same model, so a re-run gives the same forecast
    "force_row_wise": True,
    "num_threads": 2,
    "verbose": -1,
}
LGBM_ROUNDS = 150
MLFLOW_EXPERIMENT = "sales_store_category_7d"


def _conninfo(values: dict, prefix: str, pg_fallback: bool) -> dict:
    def get(*keys: str, default: str | None = None) -> str | None:
        for k in keys:
            if values.get(k):
                return values[k]
        return default

    pg = pg_fallback
    return {
        "host": get(f"{prefix}HOST", *(["PGHOST"] if pg else [])),
        "port": get(f"{prefix}PORT", *(["PGPORT"] if pg else []), default="5432"),
        "dbname": get(f"{prefix}NAME", *(["PGDATABASE"] if pg else [])),
        "user": get(f"{prefix}USER", *(["PGUSER"] if pg else [])),
        "password": get(f"{prefix}PASSWORD", *(["PGPASSWORD"] if pg else [])),
    }


@dataclass(frozen=True)
class Settings:
    src: dict  # read-only source connection (psycopg keyword arguments)
    dw: dict  # warehouse connection
    src_schema: str = "sales"
    mlflow_uri: str | None = None
    replay_cutoff: datetime = datetime.fromisoformat(DEFAULT_REPLAY_CUTOFF)
    lgbm_params: dict = field(default_factory=lambda: dict(LGBM_PARAMS))
    lgbm_rounds: int = LGBM_ROUNDS
    mlflow_experiment: str = MLFLOW_EXPERIMENT


def load_values(env_file: Path | None = None) -> dict:
    """Merge the .env file with the process environment (environment wins)."""
    env_file = Path(env_file or os.environ.get("PIPELINE_ENV_FILE") or PROJECT_ROOT / ".env")
    values = dict(dotenv_values(env_file)) if env_file.exists() else {}
    values.update(os.environ)  # an environment variable set to "" also wins (e.g. MLFLOW_TRACKING_URI= turns MLflow off)
    return values


def load_settings(env_file: Path | None = None, *, test_db: bool = False) -> Settings:
    v = load_values(env_file)
    dw = _conninfo(v, "DW_", pg_fallback=False)
    if test_db:
        dw["dbname"] = v.get("DW_TEST_NAME") or "sales_dw_test"
    missing = [k for k, val in dw.items() if not val]
    if missing:
        raise SystemExit(f"Warehouse settings missing in .env: DW_{', DW_'.join(m.upper() for m in missing)}")
    cutoff = datetime.fromisoformat(v.get("REPLAY_CUTOFF") or DEFAULT_REPLAY_CUTOFF)
    return Settings(
        src=_conninfo(v, "DB_", pg_fallback=True),
        dw=dw,
        src_schema=v.get("SRC_SCHEMA") or "sales",
        mlflow_uri=v.get("MLFLOW_TRACKING_URI") or None,
        replay_cutoff=cutoff.astimezone(timezone.utc),
    )
