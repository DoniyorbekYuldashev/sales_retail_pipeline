"""Leakage tests: a row that arrived after the origin must not be visible at the origin."""

import pandas as pd
import pytest

from mc.features import Dataset, FrameBuilder, attach_target, origin_features


@pytest.fixture
def ds() -> Dataset:
    t = pd.to_datetime
    demand = pd.DataFrame({
        "store_id": ["S1"] * 4,
        "item_id": ["P1"] * 4,
        "qty": [1.0, 2.0, 3.0, 4.0],
        "unit_price": [10.0] * 4,
        "discount_pct": [0.0] * 4,
        "day": t(["2026-11-01", "2026-11-05", "2026-11-07", "2026-11-09"]),
        # the Nov 7 order arrived late, on Nov 9
        "loaded": t(["2026-11-01 10:00", "2026-11-05 10:00", "2026-11-09 08:00", "2026-11-09 12:00"]),
    })
    stores = pd.DataFrame({"store_id": ["S1", "S2"], "store_type": ["mall", "street"], "city": ["A", "B"],
                           "opened_date": t(["2020-01-01", "2020-01-01"])})
    items = pd.DataFrame({"item_id": ["P1"], "category": ["C"], "brand": ["B"], "list_price": [10.0],
                          "cost_price": [5.0], "is_active": [1.0]})
    return Dataset.from_frames(demand, stores, items, "store_product")


def _row(frame, store, day):
    r = frame[(frame["store_id"] == store) & (frame["day"] == pd.Timestamp(day))]
    assert len(r) == 1
    return r.iloc[0]


def test_late_row_invisible_at_origin(ds):
    f = origin_features(ds, "2026-11-08", horizon=7)
    r = _row(f, "S1", "2026-11-08")
    # known on Nov 8: Nov 1 (1) and Nov 5 (2); the Nov 7 row (3) only arrived on Nov 9
    assert r["pair_mean_7"] == pytest.approx(3 / 7)
    assert r["pair_days_since_last"] == 3          # last known sale Nov 5
    assert r["lag_1w"] == 1.0                       # Nov 1 = same weekday one week before Nov 8


def test_unsold_store_gets_zeros(ds):
    f = origin_features(ds, "2026-11-08", horizon=7)
    assert _row(f, "S2", "2026-11-08")["pair_mean_28"] == 0


def test_training_target_only_uses_rows_known_at_eval_origin(ds):
    f = origin_features(ds, "2026-11-02", horizon=7)    # targets Nov 2..8
    asof = attach_target(f, ds, asof="2026-11-08")
    final = attach_target(f, ds, asof=None)
    assert _row(asof, "S1", "2026-11-07")["y"] == 0     # not loaded yet on Nov 8
    assert _row(final, "S1", "2026-11-07")["y"] == 3


def test_training_origins_end_before_eval_origin(ds):
    b = FrameBuilder(ds, horizon=7, warmup_days=0)
    tr = b.train_frame("2026-11-09")
    assert tr["day"].max() < pd.Timestamp("2026-11-09")
