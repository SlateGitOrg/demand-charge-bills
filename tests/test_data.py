"""The generated data set: its properties and the patterns planted in it."""

from __future__ import annotations

import datetime as dt
import hashlib

import numpy as np
import pandas as pd
import pytest

from demand_charge_bills.generator import (
    MAX_GAP_DAYS,
    MIN_GAP_DAYS,
    STORES,
    generate,
    read_schedule,
)


@pytest.fixture(scope="module")
def data():
    return generate()


def digest(frame: pd.DataFrame) -> str:
    return hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=False).values.tobytes()
    ).hexdigest()


def test_generation_is_deterministic(data):
    assert digest(generate().intervals) == digest(data.intervals)
    assert digest(generate(seed=7).intervals) != digest(data.intervals)


def test_size_and_resolution(data):
    frame = data.intervals
    per_store = frame.groupby("store").size()
    assert len(per_store) == 8
    assert (
        per_store["S01"] == 1096 * 96
    )  # 2024 is a leap year; DST adds and removes 4 intervals a year
    assert 790_000 < len(frame) < 810_000
    assert (frame["kwh"] > 0).all()
    assert (np.round(frame["kwh"] * 100) / 100 == frame["kwh"]).all()  # meter reads to 0.01 kWh


def test_read_schedules_are_28_to_33_days_apart(data):
    for store, reads in data.reads.items():
        gaps = [(b - a).days for a, b in zip(reads, reads[1:], strict=False)]
        assert min(gaps) >= MIN_GAP_DAYS and max(gaps) <= MAX_GAP_DAYS, store
        assert reads[0] >= dt.date(2023, 1, 1) and reads[-1] <= dt.date(2026, 1, 1)


def test_planted_read_dates(data):
    assert dt.date(2024, 9, 12) in data.reads["S07"]
    assert data.reads["S05"][0] == dt.date(2024, 3, 1)


def test_read_schedule_is_seeded():
    spec = STORES[0]
    assert read_schedule(spec, 1, 0) == read_schedule(spec, 1, 0)
    assert read_schedule(spec, 1, 0) != read_schedule(spec, 2, 0)


def test_s05_has_no_data_before_it_opens(data):
    s05 = data.intervals[data.intervals["store"] == "S05"]
    first_end = s05["interval_end_utc"].min()
    # 2024-03-01 00:15 local (CST, UTC-6) is 06:15 UTC.
    assert first_end == pd.Timestamp("2024-03-01 06:15:00")


def test_s03_compressor_failure_adds_140_kw_for_an_hour(engine):
    series = engine.series("S03")
    window = (series.local >= pd.Timestamp("2024-07-16 15:00")) & (
        series.local < pd.Timestamp("2024-07-16 16:00")
    )
    same_hour_before = (series.local >= pd.Timestamp("2024-07-09 15:00")) & (
        series.local < pd.Timestamp("2024-07-09 16:00")
    )
    spike = series.kwh_units[window] * 4 / 100
    baseline = series.kwh_units[same_hour_before] * 4 / 100
    assert len(spike) == 4
    assert (spike - baseline).mean() > 120


def test_s08_ev_charger_lifts_weekday_evenings_in_2025(engine):
    series = engine.series("S08")
    hour = np.asarray(series.local.hour)
    weekday = np.asarray(series.local.day_of_week) < 5
    evening = (hour >= 17) & (hour < 19) & weekday
    summer_free = ~np.isin(np.asarray(series.local.month), [6, 7, 8, 9])
    year = np.asarray(series.local.year)
    kw = series.kwh_units * 4 / 100
    before = kw[evening & summer_free & (year == 2024)].mean()
    after = kw[evening & summer_free & (year == 2025)].mean()
    assert after - before == pytest.approx(45, abs=6)
    other = engine.series("S01")
    kw1 = other.kwh_units * 4 / 100
    assert (
        abs(
            kw1[evening & summer_free & (year == 2025)].mean()
            - kw1[evening & summer_free & (year == 2024)].mean()
        )
        < 6
    )


def test_loads_are_realistic(engine):
    series = engine.series("S01")
    kw = series.kwh_units * 4 / 100
    assert 90 < kw.mean() < 220
    summer = np.isin(np.asarray(series.local.month), [7, 8])
    winter = np.isin(np.asarray(series.local.month), [1, 2])
    assert kw[summer].mean() > kw[winter].mean() + 15
