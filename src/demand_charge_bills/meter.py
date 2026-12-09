"""Interval meter data: DuckDB storage, UTC conversion, billing cycles and cycle summaries.

Meters report interval-ending kWh. The database stores the interval start in UTC, so an
interval ending at 00:00 local on a read date starts at 23:45 the day before and belongs to
the earlier cycle. A cycle covers [read at 00:00 local, next read at 00:00 local) by interval
start.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import numpy as np
import pandas as pd

from .billing import CycleStats
from .tariff import Tariff

INTERVAL = pd.Timedelta(minutes=15)
INTERVALS_PER_HOUR = 4


@dataclass(frozen=True)
class StoreInfo:
    store_id: str
    name: str
    opened: dt.date


@dataclass
class MeterData:
    """What a meter-data source hands to the database."""

    stores: list[StoreInfo]
    intervals: pd.DataFrame  # store, interval_end_utc (naive UTC), kwh
    reads: dict[str, list[dt.date]]


def parse_interval_end(values: Iterable[str]) -> pd.DatetimeIndex:
    """Parse ISO timestamps with a UTC offset (as a meter export has) into naive UTC."""
    parsed = pd.to_datetime(list(values), utc=True, format="ISO8601")
    return pd.DatetimeIndex(parsed).tz_localize(None).as_unit("ns")


def interval_start_utc(end_utc: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Interval-ending UTC timestamps to interval-start UTC."""
    return (end_utc - INTERVAL).as_unit("ns")


def kw_from_kwh(kwh: float) -> float:
    """Average demand over a 15-minute interval."""
    return kwh * INTERVALS_PER_HOUR


def local_midnight_utc(day: dt.date, tz: ZoneInfo) -> np.datetime64:
    stamp = pd.Timestamp(day).tz_localize(tz).tz_convert("UTC").tz_localize(None)
    return np.datetime64(stamp.as_unit("ns").to_datetime64(), "ns")


def fmt_local(ts: pd.Timestamp, tz: ZoneInfo) -> str:
    """Local wall-clock label of a UTC timestamp, with its UTC offset."""
    local = ts.tz_convert(tz)
    offset = local.strftime("%z")
    return f"{local:%Y-%m-%d %H:%M}{offset[:3]}:{offset[3:]}"


def fmt_utc(ts: pd.Timestamp) -> str:
    return f"{ts.tz_convert('UTC'):%Y-%m-%d %H:%M:%S}"


# --- DuckDB -------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE stores (store VARCHAR PRIMARY KEY, name VARCHAR, opened DATE);
CREATE TABLE reads (store VARCHAR, read_date DATE);
CREATE TABLE intervals (store VARCHAR, ts_utc TIMESTAMP, kwh DOUBLE);
"""


def write_database(path: str | Path, data: MeterData) -> None:
    """Create a fresh database holding the stores, read schedules and interval data."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for stale in (path, path.with_name(path.name + ".wal")):
        if stale.exists():
            stale.unlink()
    con = duckdb.connect(str(path))
    try:
        con.execute(_SCHEMA)
        con.executemany(
            "INSERT INTO stores VALUES (?, ?, ?)",
            [(s.store_id, s.name, s.opened) for s in data.stores],
        )
        con.executemany(
            "INSERT INTO reads VALUES (?, ?)",
            [(store, day) for store, days in sorted(data.reads.items()) for day in sorted(days)],
        )
        load_intervals(con, data.intervals)
    finally:
        con.close()


def load_intervals(con: duckdb.DuckDBPyConnection, frame: pd.DataFrame) -> None:
    """Insert interval-ending data, storing interval-start UTC."""
    ends = pd.DatetimeIndex(frame["interval_end_utc"]).as_unit("ns")
    table = pd.DataFrame(
        {
            "store": frame["store"].astype(str).to_numpy(),
            "ts_utc": interval_start_utc(ends).to_numpy(),
            "kwh": frame["kwh"].to_numpy(dtype=float),
        }
    ).sort_values(["store", "ts_utc"], kind="stable")
    con.register("incoming_intervals", table)
    try:
        con.execute("INSERT INTO intervals SELECT store, ts_utc, kwh FROM incoming_intervals")
    finally:
        con.unregister("incoming_intervals")


def open_database(path: str | Path, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    if not Path(path).exists():
        raise FileNotFoundError(f"database not found: {path} (run `demand-charge-bills generate`)")
    return duckdb.connect(str(path), read_only=read_only)


def list_stores(con: duckdb.DuckDBPyConnection) -> list[StoreInfo]:
    rows = con.execute("SELECT store, name, opened FROM stores ORDER BY store").fetchall()
    return [StoreInfo(*row) for row in rows]


def read_dates(con: duckdb.DuckDBPyConnection, store: str) -> list[dt.date]:
    rows = con.execute(
        "SELECT read_date FROM reads WHERE store = ? ORDER BY read_date", [store]
    ).fetchall()
    return [row[0] for row in rows]


def load_series(con: duckdb.DuckDBPyConnection, store: str, tariff: Tariff) -> StoreSeries:
    frame = con.execute(
        "SELECT ts_utc, kwh FROM intervals WHERE store = ? ORDER BY ts_utc", [store]
    ).df()
    if frame.empty:
        raise KeyError(f"no interval data for store {store}")
    ts = pd.DatetimeIndex(frame["ts_utc"]).as_unit("ns").to_numpy()
    units = np.rint(frame["kwh"].to_numpy(dtype=float) * 100).astype(np.int64)
    return StoreSeries(store, ts, units, read_dates(con, store), tariff)


# --- Series and cycles --------------------------------------------------------------------


@dataclass(frozen=True)
class CycleSpan:
    start_date: dt.date
    read_date: dt.date
    lo: int
    hi: int


class StoreSeries:
    """One store's intervals in time order, with its billing cycles."""

    def __init__(
        self,
        store: str,
        ts: np.ndarray,
        kwh_units: np.ndarray,
        reads: list[dt.date],
        tariff: Tariff,
    ) -> None:
        if len(ts) != len(kwh_units):
            raise ValueError("timestamps and kWh must have equal length")
        if len(ts) > 1 and not np.all(np.diff(ts.astype("int64")) > 0):
            raise ValueError(f"{store}: interval timestamps must be strictly increasing")
        self.store = store
        self.tariff = tariff
        self.ts = ts
        self.kwh_units = kwh_units
        utc_index = pd.DatetimeIndex(ts).tz_localize("UTC")
        self.utc_index = utc_index
        self.local = utc_index.tz_convert(tariff.tz).tz_localize(None)
        self.on_peak = tariff.on_peak_mask(self.local)
        ordered = sorted(reads)
        edges = [local_midnight_utc(day, tariff.tz) for day in ordered]
        cuts = np.searchsorted(ts, np.array(edges, dtype="datetime64[ns]"), side="left")
        self.cycles: list[CycleSpan] = []
        for k in range(len(ordered) - 1):
            lo, hi = int(cuts[k]), int(cuts[k + 1])
            if hi > lo:
                self.cycles.append(CycleSpan(ordered[k], ordered[k + 1], lo, hi))
        self._los = [c.lo for c in self.cycles]

    def __len__(self) -> int:
        return len(self.ts)

    def timestamp(self, idx: int) -> pd.Timestamp:
        return self.utc_index[idx]

    def index_of(self, ts_utc: pd.Timestamp) -> int:
        """Index of the interval starting at this instant."""
        key = np.datetime64(
            ts_utc.tz_convert("UTC").tz_localize(None).as_unit("ns").to_datetime64()
        )
        pos = int(np.searchsorted(self.ts, key))
        if pos >= len(self.ts) or self.ts[pos] != key:
            raise KeyError(f"{self.store}: no interval starts at {fmt_utc(ts_utc)} UTC")
        return pos

    def cycle_index(self, idx: int) -> int:
        """Position in `cycles` of the cycle holding interval `idx`."""
        k = int(np.searchsorted(self._los, idx, side="right")) - 1
        if k < 0 or idx >= self.cycles[k].hi:
            raise KeyError(f"{self.store}: interval {idx} is not inside a billed cycle")
        return k

    def kw_at(self, idx: int) -> float:
        return float(self.kwh_units[idx]) / 25

    def cycle_stats(self, k: int, clip: tuple[int, int] | None = None) -> CycleStats:
        """Summarise cycle `k`.

        `clip=(idx, units)` lowers the demand of interval `idx` by `units` for the peak
        figures only. kWh is left alone: a shaved kW is load moved to another time, so the
        energy charge does not change.
        """
        span = self.cycles[k]
        load = self.kwh_units[span.lo : span.hi]
        peak_load = load
        if clip is not None:
            idx, units = clip
            peak_load = load.copy()
            j = idx - span.lo
            peak_load[j] = max(0, int(peak_load[j]) - units)
        on_peak = self.on_peak[span.lo : span.hi]
        peak_pos = int(np.argmax(peak_load))
        kwh_on = int(load[on_peak].sum())
        sop_units, sop_ts = 0, None
        if on_peak.any():
            masked = np.where(on_peak, peak_load, -1)
            sop_pos = int(np.argmax(masked))
            sop_units, sop_ts = int(masked[sop_pos]), self.utc_index[span.lo + sop_pos]
        return CycleStats(
            store=self.store,
            start_date=span.start_date,
            read_date=span.read_date,
            n_intervals=span.hi - span.lo,
            kwh_on_units=kwh_on,
            kwh_off_units=int(load.sum()) - kwh_on,
            peak_units=int(peak_load[peak_pos]),
            peak_ts=self.utc_index[span.lo + peak_pos],
            sop_units=sop_units,
            sop_ts=sop_ts,
        )

    def all_stats(self) -> list[CycleStats]:
        return [self.cycle_stats(k) for k in range(len(self.cycles))]
