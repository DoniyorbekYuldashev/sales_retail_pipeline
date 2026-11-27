"""The run context: everything a step needs to know about the interval it processes.

All time bounds come from the interval [start, end). Nothing here looks at the clock, so the same
interval gives the same batch_id, the same forecast origin and the same result whenever it runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import BUSINESS_TZ, HORIZON_DAYS, Settings

TZ = ZoneInfo(BUSINESS_TZ)


def parse_ts(text: str) -> datetime:
    """'2026-11-09', '2026-11-09T00:00:00+00:00' or '...Z' -> aware UTC datetime (date only = UTC midnight)."""
    ts = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def last_complete_business_date(ts: datetime) -> date:
    """The last Tashkent business day that had fully ended at moment `ts`.

    Example: ts = Nov 16 00:00 UTC = Nov 16 05:00 in Tashkent -> Nov 15 is the last complete day.
    (Rows that arrive late for Nov 15 are fixed by the next run's mart rebuild.)
    """
    return ts.astimezone(TZ).date() - timedelta(days=1)


@dataclass(frozen=True)
class RunContext:
    settings: Settings
    start: datetime
    end: datetime
    run_id: str

    def __post_init__(self) -> None:
        if self.start >= self.end:
            raise ValueError(f"interval start {self.start} must be before end {self.end}")
        if self.end > self.settings.replay_cutoff:
            raise ValueError(
                f"interval end {self.end:%Y-%m-%d %H:%M} UTC is after the frozen replay cutoff "
                f"{self.settings.replay_cutoff:%Y-%m-%d %H:%M} UTC (the source is live; set REPLAY_CUTOFF to move it)"
            )

    @property
    def batch_id(self) -> str:
        """Deterministic name of this interval, e.g. 20261109T0000_20261116T0000 (UTC)."""
        return f"{self.start:%Y%m%dT%H%M}_{self.end:%Y%m%dT%H%M}"

    @property
    def origin_date(self) -> date:
        """Forecast origin: last complete business day at the interval end."""
        return last_complete_business_date(self.end)

    @property
    def horizon_dates(self) -> list[date]:
        return [self.origin_date + timedelta(days=h) for h in range(1, HORIZON_DAYS + 1)]
