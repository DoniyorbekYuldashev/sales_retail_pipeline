"""Origin-anchored features.

One row = (origin, store, item, target day). Every feature is computed from what the
database contained at the origin: rows with loaded_at < origin. Late rows (ordered before
the origin but loaded after it) are therefore invisible, exactly as in production.

Training targets for an evaluation origin E use only rows loaded before E as well, so
nothing that arrived after E can leak into training.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

PAIR = ["store_id", "item_id"]
KEY_COLS = ["origin", "store_id", "item_id", "day"]
CAT_CANDIDATES = ["store_id", "item_id", "store_type", "city", "category", "brand"]
WINDOWS = (7, 14, 28)
DAY = pd.Timedelta(days=1)


@dataclass
class Dataset:
    demand: pd.DataFrame  # store_id, item_id, qty, unit_price, discount_pct, day (local), loaded (local)
    stores: pd.DataFrame  # store_id, store_type, city, opened_date
    items: pd.DataFrame   # item_id + static attributes
    level: str
    first_day: pd.Timestamp
    cat_levels: dict

    @classmethod
    def from_frames(cls, demand: pd.DataFrame, stores: pd.DataFrame, items: pd.DataFrame, level: str) -> "Dataset":
        demand, stores, items = demand.copy(), stores.copy(), items.copy()
        demand["store_id"] = demand["store_id"].astype(str)
        demand["item_id"] = demand["item_id"].astype(str)
        stores["store_id"] = stores["store_id"].astype(str)
        items["item_id"] = items["item_id"].astype(str)
        cat_levels = {
            "store_id": sorted(stores["store_id"].unique()),
            "item_id": sorted(items["item_id"].unique()),
        }
        for c in ("store_type", "city"):
            if c in stores:
                cat_levels[c] = sorted(stores[c].dropna().astype(str).unique())
        for c in ("category", "brand"):
            if c in items:
                cat_levels[c] = sorted(items[c].dropna().astype(str).unique())
        first_day = pd.Timestamp(demand["day"].min()).normalize()
        return cls(demand, stores, items, level, first_day, cat_levels)

    def subset_items(self, n: int) -> "Dataset":
        """Keep the n best-selling items (for quick smoke tests)."""
        top = self.demand.groupby("item_id")["qty"].sum().nlargest(n).index
        return Dataset(
            demand=self.demand[self.demand["item_id"].isin(top)],
            stores=self.stores,
            items=self.items[self.items["item_id"].isin(top)],
            level=self.level,
            first_day=self.first_day,
            cat_levels=self.cat_levels,
        )


def load_dataset(cfg: dict, base_dir: Path) -> Dataset:
    snap = base_dir / cfg["data_dir"]
    if not (snap / "orders.parquet").exists():
        raise FileNotFoundError(f"No snapshot in {snap}. Run `python -m mc.export_data` first.")
    orders = pd.read_parquet(snap / "orders.parquet")
    products = pd.read_parquet(snap / "products.parquet")
    stores = pd.read_parquet(snap / "stores.parquet")

    tz = cfg.get("timezone", "UTC")

    def to_local(s: pd.Series) -> pd.Series:
        return pd.to_datetime(s, utc=True).dt.tz_convert(tz).dt.tz_localize(None)

    orders["day"] = to_local(orders["ordered_at"]).dt.normalize()
    orders["loaded"] = to_local(orders["loaded_at"])
    demand = orders[orders["status"].isin(cfg["target"]["statuses"])].rename(columns={"quantity": "qty"})
    demand = demand.assign(qty=demand["qty"].astype("float64"))

    stores = stores[["store_id", "store_type", "city", "opened_date"]].copy()
    stores["opened_date"] = pd.to_datetime(stores["opened_date"])

    level = cfg.get("level", "store_product")
    if level == "store_product":
        demand = demand.assign(item_id=demand["product_id"])
        items = products.rename(columns={"product_id": "item_id", "unit_price": "list_price"})[
            ["item_id", "category", "brand", "list_price", "cost_price", "is_active"]
        ].copy()
        items["is_active"] = items["is_active"].astype("float64")
    elif level == "store_category":
        demand = demand.merge(products[["product_id", "category"]], on="product_id", how="left")
        demand = demand.assign(item_id=demand["category"])
        items = pd.DataFrame({"item_id": sorted(products["category"].unique())})
    else:
        raise ValueError(f"unknown level: {level}")

    cols = ["store_id", "item_id", "qty", "unit_price", "discount_pct", "day", "loaded"]
    return Dataset.from_frames(demand[cols], stores, items, level)


def _window(df: pd.DataFrame, origin: pd.Timestamp, days: int) -> pd.DataFrame:
    return df[df["day"] >= origin - days * DAY]


def _merge(frame: pd.DataFrame, s: pd.Series, name: str, on) -> pd.DataFrame:
    return frame.merge(s.rename(name).reset_index(), on=on, how="left")


def origin_features(ds: Dataset, origin, horizon: int) -> pd.DataFrame:
    """Feature rows for every (store, item) x target day in [origin, origin + horizon)."""
    origin = pd.Timestamp(origin).normalize()
    d = ds.demand
    known = d[(d["loaded"] < origin) & (d["day"] < origin)]
    daily = known.groupby(PAIR + ["day"], as_index=False)["qty"].sum()
    days_avail = max((origin - ds.first_day).days, 1)

    stores = ds.stores
    stores = stores[stores["opened_date"].isna() | (stores["opened_date"] <= origin)]
    feats = stores[["store_id"]].merge(ds.items[["item_id"]], how="cross")

    # static attributes
    feats = feats.merge(stores, on="store_id", how="left")
    feats["store_age_days"] = (origin - feats.pop("opened_date")).dt.days
    feats = feats.merge(ds.items, on="item_id", how="left")

    # pair history
    for w in WINDOWS:
        s = _window(daily, origin, w).groupby(PAIR)["qty"].sum() / min(w, days_avail)
        feats = _merge(feats, s, f"pair_mean_{w}", PAIR)
    w28 = _window(daily, origin, 28)
    feats = _merge(feats, w28.groupby(PAIR)["day"].nunique() / min(28, days_avail), "pair_nonzero_share_28", PAIR)
    g = daily.groupby(PAIR)["day"]
    span = pd.DataFrame({
        "pair_days_since_last": (origin - g.max()).dt.days,
        "pair_age_days": (origin - g.min()).dt.days,
    }).reset_index()
    feats = feats.merge(span, on=PAIR, how="left")
    feats["pair_days_since_last"] = feats["pair_days_since_last"].fillna(days_avail + 1)
    feats["pair_age_days"] = feats["pair_age_days"].fillna(0)

    # store and item levels
    store_daily = daily.groupby(["store_id", "day"], as_index=False)["qty"].sum()
    item_daily = daily.groupby(["item_id", "day"], as_index=False)["qty"].sum()
    for w in (7, 28):
        feats = _merge(feats, _window(store_daily, origin, w).groupby("store_id")["qty"].sum() / min(w, days_avail),
                       f"store_mean_{w}", "store_id")
        feats = _merge(feats, _window(item_daily, origin, w).groupby("item_id")["qty"].sum() / min(w, days_avail),
                       f"item_mean_{w}", "item_id")
    if "category" in feats.columns:
        sc = w28.merge(ds.items[["item_id", "category"]], on="item_id").groupby(["store_id", "category"])["qty"].sum()
        feats = _merge(feats, sc / min(28, days_avail), "store_cat_mean_28", ["store_id", "category"])

    # whole-chain level
    tot = daily.groupby("day")["qty"].sum()
    last7 = tot[tot.index >= origin - 7 * DAY].sum() / min(7, days_avail)
    prev_days = min(7, max(days_avail - 7, 0))
    prev7 = tot[(tot.index >= origin - 14 * DAY) & (tot.index < origin - 7 * DAY)].sum() / prev_days if prev_days else np.nan
    feats["global_mean_7"] = last7
    feats["global_trend_7"] = last7 / prev7 if prev7 and prev7 > 0 else 1.0

    # prices actually paid in the last 28 days
    k28 = known[known["day"] >= origin - 28 * DAY]
    price = k28.groupby("item_id").agg(item_avg_price_28=("unit_price", "mean"),
                                       item_avg_discount_28=("discount_pct", "mean")).reset_index()
    feats = feats.merge(price, on="item_id", how="left")
    if "list_price" in feats.columns:
        feats["price_ratio_28"] = feats["item_avg_price_28"] / feats["list_price"]

    feats["history_days"] = days_avail

    # expand to target days (known-future calendar)
    days = pd.date_range(origin, periods=horizon, freq="D")
    cal = pd.DataFrame({
        "day": days,
        "h": np.arange(1, horizon + 1),
        "dow": days.day_of_week,
        "is_weekend": (days.day_of_week >= 5).astype(int),
        "dom": days.day,
    })
    frame = feats.merge(cal, how="cross")

    # weekday profiles over the last 4 weeks
    hist_days = pd.date_range(max(origin - 28 * DAY, ds.first_day), origin - DAY, freq="D")
    n_dow = pd.Series(hist_days.day_of_week).value_counts().reindex(range(7), fill_value=0).clip(lower=1)
    n_dow.index.name = "dow"
    w28 = w28.assign(dow=w28["day"].dt.day_of_week)

    pair_dow = w28.groupby(PAIR + ["dow"])["qty"].sum()
    pair_dow = pair_dow / n_dow.loc[pair_dow.index.get_level_values("dow")].to_numpy()
    frame = _merge(frame, pair_dow, "pair_dow_mean_4w", PAIR + ["dow"])

    store_dow = w28.groupby(["store_id", "dow"])["qty"].sum()
    store_dow = store_dow / n_dow.loc[store_dow.index.get_level_values("dow")].to_numpy()
    frame = _merge(frame, store_dow, "store_dow_mean_4w", ["store_id", "dow"])
    frame["store_dow_index"] = (frame["store_dow_mean_4w"] / frame["store_mean_28"]).replace([np.inf, -np.inf], np.nan)

    tot_dow = w28.groupby("dow")["qty"].sum() / n_dow
    tot_mean = w28["qty"].sum() / min(28, days_avail)
    frame = _merge(frame, (tot_dow / tot_mean) if tot_mean > 0 else tot_dow * 0 + 1.0, "global_dow_index", "dow")

    # same weekday 1 and 2 weeks before the target day (only if that day is before the origin)
    for k in (1, 2):
        lag = daily.assign(day=daily["day"] + 7 * k * DAY).rename(columns={"qty": f"lag_{k}w"})
        frame = frame.merge(lag, on=PAIR + ["day"], how="left")
        frame.loc[frame["day"] - 7 * k * DAY >= origin, f"lag_{k}w"] = np.nan

    # missing history means "no sales"
    zero_fill = [c for c in frame.columns if c.startswith(("pair_", "store_mean", "item_mean", "store_cat", "store_dow_mean", "lag_"))]
    frame[zero_fill] = frame[zero_fill].fillna(0)
    frame["store_dow_index"] = frame["store_dow_index"].fillna(1.0)
    frame["global_dow_index"] = frame["global_dow_index"].fillna(1.0)
    frame.loc[frame["day"] - 7 * DAY >= origin, "lag_1w"] = np.nan  # keep NaN where a lag is truly unknown
    frame.loc[frame["day"] - 14 * DAY >= origin, "lag_2w"] = np.nan

    frame.insert(0, "origin", origin)
    for c, levels in ds.cat_levels.items():
        if c in frame.columns:
            frame[c] = pd.Categorical(frame[c].astype(str), categories=levels)
    num = [c for c in frame.columns if c not in KEY_COLS and c not in ds.cat_levels]
    frame[num] = frame[num].astype("float32")
    return frame


def attach_target(frame: pd.DataFrame, ds: Dataset, asof=None) -> pd.DataFrame:
    """Add y = demand on (store, item, day). With asof, only rows loaded before asof count."""
    d = ds.demand if asof is None else ds.demand[ds.demand["loaded"] < pd.Timestamp(asof)]
    t = d.groupby(PAIR + ["day"], as_index=False)["qty"].sum().rename(columns={"qty": "y"})
    for c in PAIR:
        t[c] = pd.Categorical(t[c], categories=frame[c].cat.categories)
    out = frame.drop(columns=["y"], errors="ignore").merge(t, on=PAIR + ["day"], how="left")
    out["y"] = out["y"].fillna(0).astype("float32")
    return out


class FrameBuilder:
    """Builds and caches feature frames per origin."""

    def __init__(self, ds: Dataset, horizon: int, warmup_days: int, stride_days: int = 1):
        self.ds, self.horizon, self.warmup, self.stride = ds, int(horizon), int(warmup_days), int(stride_days)
        self._cache: dict[pd.Timestamp, pd.DataFrame] = {}

    def features(self, origin) -> pd.DataFrame:
        origin = pd.Timestamp(origin).normalize()
        if origin not in self._cache:
            self._cache[origin] = origin_features(self.ds, origin, self.horizon)
        return self._cache[origin]

    def eval_frame(self, origin) -> pd.DataFrame:
        """Features as of the origin, targets = final actuals."""
        return attach_target(self.features(origin), self.ds, asof=None)

    def training_origins(self, eval_origin) -> pd.DatetimeIndex:
        eval_origin = pd.Timestamp(eval_origin).normalize()
        first = self.ds.first_day + self.warmup * DAY
        last = eval_origin - self.horizon * DAY
        if last < first:
            raise ValueError(f"Not enough history before {eval_origin.date()} (need {self.warmup + self.horizon} days)")
        return pd.date_range(first, last, freq=f"{self.stride}D")

    def train_frame(self, eval_origin) -> pd.DataFrame:
        """All training origins whose 7 target days end before eval_origin, targets known at eval_origin."""
        parts = [attach_target(self.features(o), self.ds, asof=eval_origin) for o in self.training_origins(eval_origin)]
        return pd.concat(parts, ignore_index=True)


def feature_columns(frame: pd.DataFrame) -> tuple[list[str], list[str]]:
    cat = [c for c in CAT_CANDIDATES if c in frame.columns]
    num = [c for c in frame.columns if c not in KEY_COLS and c not in cat and c != "y"]
    return cat, num
