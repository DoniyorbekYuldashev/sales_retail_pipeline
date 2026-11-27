"""ELT + forecasting pipeline: live `sales` Postgres -> local warehouse `sales_dw` -> 7-day LightGBM forecast.

Layers (one Postgres schema each):
    stg   raw copy of each batch, exactly as extracted
    core  clean tables, one row per order / payment / product / store
    mart  store x category x business day, zero-filled, plus model features
    ml    forecasts and forecast-vs-actual accuracy
    meta  watermarks and the run log

Run one interval:  python -m pipeline.run --start 2026-11-09 --end 2026-11-16
"""
