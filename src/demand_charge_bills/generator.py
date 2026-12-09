"""Seeded synthetic meter data for eight grocery stores, 2023-2025, 15-minute resolution.

Load (kW) = refrigeration base + condenser load that rises with outdoor temperature
          + air conditioning driven by a seeded temperature curve
          + lighting and plug load that follow opening hours (06:00-23:00)
          + a 30-minute defrost cycle every six hours
          + 1.2% multiplicative meter noise.

Planted patterns the analysis has to recover:
  S03  compressor failure on 2024-07-16 15:00-16:00 local adds 140 kW and sets the ratchet.
  S05  opens 2024-03-01, so its ratchet history starts short.
  S07  its utility bill for the cycle read on 2024-09-12 (see fixtures.py) overstates demand.
  S08  adds an EV charger in 2025: +45 kW on weekdays 17:00-19:00.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .meter import MeterData, StoreInfo

SEED = 2026
TIMEZONE = "America/Chicago"
FIRST_DAY = dt.date(2023, 1, 1)
END_DAY = dt.date(2026, 1, 1)  # exclusive
MIN_GAP_DAYS = 28
MAX_GAP_DAYS = 33

S03_FAILURE_START = pd.Timestamp("2024-07-16 15:00")
S03_FAILURE_END = pd.Timestamp("2024-07-16 16:00")
S03_FAILURE_KW = 140.0
S08_EV_FROM = pd.Timestamp("2025-01-01")
S08_EV_KW = 45.0
UTILITY_ERROR_STORE = "S07"
UTILITY_ERROR_READ = dt.date(2024, 9, 12)


@dataclass(frozen=True)
class StoreSpec:
    store_id: str
    name: str
    base_kw: float
    ac_kw_per_degree: float
    lights_open_kw: float
    lights_closed_kw: float
    defrost_kw: float
    defrost_offset_hours: float
    opened: dt.date
    anchor_read: dt.date  # one meter read date; the rest follow at 28-33 day gaps
    reads_before_anchor: bool = True


STORES = [
    StoreSpec(
        "S01", "Maple Grove", 118, 3.1, 31, 9, 18, 0.0, dt.date(2011, 4, 2), dt.date(2023, 1, 5)
    ),
    StoreSpec(
        "S02", "Riverside", 126, 3.6, 34, 10, 20, 1.0, dt.date(2014, 9, 15), dt.date(2023, 1, 8)
    ),
    StoreSpec(
        "S03", "Harbor Point", 132, 3.9, 36, 10, 22, 2.0, dt.date(2009, 6, 1), dt.date(2023, 1, 12)
    ),
    StoreSpec(
        "S04", "Oak Park", 104, 2.8, 27, 8, 16, 3.0, dt.date(2017, 3, 20), dt.date(2023, 1, 15)
    ),
    StoreSpec(
        "S05", "Lakeview", 110, 3.0, 29, 8, 17, 0.5, dt.date(2024, 3, 1), dt.date(2024, 3, 1), False
    ),
    StoreSpec(
        "S06", "Elm Street", 98, 2.6, 25, 7, 15, 1.5, dt.date(2018, 11, 5), dt.date(2023, 1, 19)
    ),
    StoreSpec(
        "S07", "Westfield", 122, 3.4, 33, 9, 19, 2.5, dt.date(2013, 5, 10), dt.date(2024, 9, 12)
    ),
    StoreSpec(
        "S08", "Union Square", 114, 3.2, 30, 9, 18, 3.5, dt.date(2016, 8, 22), dt.date(2023, 1, 23)
    ),
]


def read_schedule(spec: StoreSpec, seed: int, index: int) -> list[dt.date]:
    """Meter read dates (00:00 local), 28-33 days apart, inside the data window."""
    rng = np.random.default_rng(np.random.SeedSequence([seed, 1000 + index]))
    reads = [spec.anchor_read]
    day = spec.anchor_read
    while True:
        day = day + dt.timedelta(days=int(rng.integers(MIN_GAP_DAYS, MAX_GAP_DAYS + 1)))
        if day > END_DAY:
            break
        reads.append(day)
    if spec.reads_before_anchor:
        day = spec.anchor_read
        while True:
            day = day - dt.timedelta(days=int(rng.integers(MIN_GAP_DAYS, MAX_GAP_DAYS + 1)))
            if day < FIRST_DAY:
                break
            reads.append(day)
    return sorted(reads)


def _timeline() -> pd.DatetimeIndex:
    tz = ZoneInfo(TIMEZONE)
    start = pd.Timestamp(FIRST_DAY).tz_localize(tz).tz_convert("UTC")
    end = pd.Timestamp(END_DAY).tz_localize(tz).tz_convert("UTC")
    return pd.date_range(start, end, freq="15min", inclusive="left").as_unit("ns")


def _daily_anomaly(seed: int, days: int) -> np.ndarray:
    """Day-to-day temperature departures (deg C), autocorrelated so heat waves last."""
    rng = np.random.default_rng(np.random.SeedSequence([seed, 0]))
    shocks = rng.normal(0.0, 3.2, size=days)
    out = np.empty(days)
    out[0] = shocks[0]
    for d in range(1, days):
        out[d] = 0.72 * out[d - 1] + shocks[d]
    return out


def generate(seed: int = SEED) -> MeterData:
    """Build the whole data set. Deterministic for a given seed."""
    starts_utc = _timeline()
    local = starts_utc.tz_convert(ZoneInfo(TIMEZONE)).tz_localize(None)
    n = len(local)
    hour = np.asarray(local.hour) + np.asarray(local.minute) / 60.0
    day_index = ((local.normalize() - pd.Timestamp(FIRST_DAY)) / pd.Timedelta(days=1)).astype(int)
    day_index = np.asarray(day_index)
    anomaly = _daily_anomaly(seed, int(day_index.max()) + 1)

    day_of_year = np.asarray(local.day_of_year) + hour / 24.0
    annual = 11.0 - 14.5 * np.cos(2 * np.pi * (day_of_year - 20.0) / 365.25)
    diurnal = 5.5 * np.sin(2 * np.pi * (hour - 9.0) / 24.0)
    temperature = annual + diurnal + anomaly[day_index]

    is_open = (hour >= 6.0) & (hour < 23.0)
    weekday = np.asarray(local.day_of_week) < 5
    weekend_factor = np.where(weekday, 1.0, 1.08)
    plug = np.where(is_open & (hour >= 7.0) & (hour < 20.0), 12.0, 4.0) * weekend_factor

    ends_utc = (starts_utc + pd.Timedelta(minutes=15)).tz_localize(None)
    frames = []
    reads: dict[str, list[dt.date]] = {}
    infos = []
    for index, spec in enumerate(STORES):
        rng = np.random.default_rng(np.random.SeedSequence([seed, 10 + index]))
        refrigeration = spec.base_kw + 0.8 * np.maximum(0.0, temperature - 10.0)
        cooling = spec.ac_kw_per_degree * np.maximum(0.0, temperature - 21.0)
        cooling = cooling * np.where(is_open, 1.0, 0.35)
        lights = np.where(is_open, spec.lights_open_kw, spec.lights_closed_kw) * weekend_factor
        defrost = np.where(((hour - spec.defrost_offset_hours) % 6.0) < 0.5, spec.defrost_kw, 0.0)
        kw = (refrigeration + cooling + lights + plug + defrost) * (1 + 0.012 * rng.normal(size=n))

        if spec.store_id == "S03":
            kw = kw + S03_FAILURE_KW * ((local >= S03_FAILURE_START) & (local < S03_FAILURE_END))
        if spec.store_id == "S08":
            ev = (local >= S08_EV_FROM) & weekday & (hour >= 17.0) & (hour < 19.0)
            kw = kw + S08_EV_KW * ev

        keep = np.asarray(local >= pd.Timestamp(spec.opened)) if spec.opened > FIRST_DAY else None
        kwh = np.round(kw / 4.0, 2)
        frame = pd.DataFrame({"store": spec.store_id, "interval_end_utc": ends_utc, "kwh": kwh})
        frames.append(frame if keep is None else frame[keep])
        reads[spec.store_id] = read_schedule(spec, seed, index)
        infos.append(StoreInfo(spec.store_id, spec.name, spec.opened))

    return MeterData(infos, pd.concat(frames, ignore_index=True), reads)
