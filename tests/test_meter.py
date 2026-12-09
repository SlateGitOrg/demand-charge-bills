from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from demand_charge_bills.billing import bill_cycles
from demand_charge_bills.meter import (
    StoreSeries,
    fmt_local,
    interval_start_utc,
    kw_from_kwh,
    parse_interval_end,
)

from .helpers import build_series, default_tariff


def test_interval_end_becomes_interval_start_in_utc():
    ends = parse_interval_end(["2024-06-01T00:00:00-05:00", "2024-12-01T00:15:00-06:00"])
    starts = interval_start_utc(ends)
    assert [str(s) for s in starts] == ["2024-06-01 04:45:00", "2024-12-01 06:00:00"]


def test_kw_is_kwh_times_four():
    assert kw_from_kwh(75.0) == 300.0


def test_interval_ending_at_midnight_on_a_read_date_belongs_to_the_earlier_cycle():
    tariff = default_tariff()
    # Reads on 2024-06-03 and 2024-06-05 (00:00 CDT = 05:00 UTC), 96 intervals a day.
    reads = [dt.date(2024, 6, 3), dt.date(2024, 6, 5), dt.date(2024, 6, 7)]
    series = build_series(tariff, reads, 40.0)
    ends = parse_interval_end(
        [
            "2024-06-05T00:00:00-05:00",  # ends exactly at the read: last interval of cycle 1
            "2024-06-05T00:15:00-05:00",  # first interval of cycle 2
        ]
    )
    starts = interval_start_utc(ends)
    first = series.index_of(pd.Timestamp(starts[0], tz="UTC"))
    second = series.index_of(pd.Timestamp(starts[1], tz="UTC"))
    assert series.cycle_index(first) == 0
    assert series.cycle_index(second) == 1
    assert series.cycles[0].hi == first + 1
    assert series.cycles[1].lo == second


def test_cycle_kwh_is_the_sum_of_its_intervals():
    tariff = default_tariff()
    series = build_series(
        tariff,
        [dt.date(2024, 6, 3), dt.date(2024, 6, 5), dt.date(2024, 6, 9)],
        40.0,
        {"2024-06-04 23:45": 80.0, "2024-06-05 00:00": 120.0},
    )
    stats = series.all_stats()
    # Cycle 1 holds 96 * 2 intervals, with the 80 kW one (20 kWh instead of 10) at its end.
    assert (stats[0].kwh_on_units + stats[0].kwh_off_units) == 192 * 1000 + 1000
    assert (stats[1].kwh_on_units + stats[1].kwh_off_units) == 384 * 1000 + 2000
    assert stats[1].peak_units == 3000


def test_spring_forward_day_has_92_intervals_and_fall_back_has_100(engine):
    series = engine.series("S01")
    days = {d: n for d, n in _intervals_per_local_day(series).items()}
    assert days[dt.date(2024, 3, 10)] == 92
    assert days[dt.date(2024, 11, 3)] == 100
    assert days[dt.date(2024, 3, 11)] == 96
    assert days[dt.date(2023, 3, 12)] == 92
    assert days[dt.date(2025, 11, 2)] == 100


def _intervals_per_local_day(series: StoreSeries) -> dict[dt.date, int]:
    days = np.asarray(series.local.normalize().values, dtype="datetime64[D]")
    unique, counts = np.unique(days, return_counts=True)
    return {u.astype(dt.date): int(c) for u, c in zip(unique, counts, strict=True)}


def test_every_cycle_kwh_matches_a_sql_sum_of_its_intervals(engine):
    tariff = engine.tariff
    for store in ("S01", "S05", "S08"):
        series = engine.series(store)
        for stats, span in zip(engine.stats(store), series.cycles, strict=True):
            lo = pd.Timestamp(span.start_date).tz_localize(tariff.tz).tz_convert("UTC")
            hi = pd.Timestamp(span.read_date).tz_localize(tariff.tz).tz_convert("UTC")
            total = engine.con.execute(
                "SELECT SUM(kwh), COUNT(*) FROM intervals"
                " WHERE store = ? AND ts_utc >= ? AND ts_utc < ?",
                [store, lo.tz_localize(None).to_pydatetime(), hi.tz_localize(None).to_pydatetime()],
            ).fetchone()
            billed = (stats.kwh_on_units + stats.kwh_off_units) / 100
            assert billed == pytest.approx(total[0], abs=1e-6)
            assert stats.n_intervals == total[1]
            expected_hours = (hi - lo).total_seconds() / 3600
            assert stats.n_intervals == expected_hours * 4  # no missing intervals


def test_non_monotonic_timestamps_are_rejected():
    tariff = default_tariff()
    ts = np.array(["2024-06-01T05:00", "2024-06-01T05:00"], dtype="datetime64[ns]")
    with pytest.raises(ValueError, match="strictly increasing"):
        StoreSeries("T", ts, np.array([1, 2], dtype=np.int64), [dt.date(2024, 6, 1)], tariff)


def test_index_of_unknown_instant_raises():
    tariff = default_tariff()
    series = build_series(tariff, [dt.date(2024, 6, 3), dt.date(2024, 6, 5)], 40.0)
    with pytest.raises(KeyError, match="no interval starts"):
        series.index_of(pd.Timestamp("2030-01-01", tz="UTC"))
    with pytest.raises(KeyError, match="not inside a billed cycle"):
        series.cycle_index(len(series) + 5)


def test_fmt_local_carries_the_offset():
    tariff = default_tariff()
    summer = pd.Timestamp("2024-07-16 20:45", tz="UTC")
    winter = pd.Timestamp("2024-01-16 20:45", tz="UTC")
    assert fmt_local(summer, tariff.tz) == "2024-07-16 15:45-05:00"
    assert fmt_local(winter, tariff.tz) == "2024-01-16 14:45-06:00"


def test_bills_reflect_cycle_length_when_the_clocks_change():
    tariff = default_tariff()
    series = build_series(tariff, [dt.date(2024, 11, 1), dt.date(2024, 11, 5)], 40.0)
    (bill,) = bill_cycles(series.all_stats(), tariff)
    assert bill.hours == 97  # four days, one of them 25 hours
    assert bill.kwh_total == 97 * 40
