"""The engine against a bill worked out by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from decimal import Decimal

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from demand_charge_bills.billing import CycleStats, bill_cycles
from demand_charge_bills.setters import trace_setters
from demand_charge_bills.shave import shave_interval

from .helpers import HAND_READS, build_series, default_tariff, hand_bills, hand_series


def test_three_cycle_hand_fixture_billed_demand_and_charges():
    bills = hand_bills()
    assert [b.billed_kw for b in bills] == [Decimal(300), Decimal(240), Decimal(260)]
    assert [b.demand_charge for b in bills] == [
        Decimal("4500.00"),
        Decimal("3600.00"),
        Decimal("3900.00"),
    ]
    assert [b.ratchet_binds for b in bills] == [False, True, False]
    assert [b.peak_kw for b in bills] == [Decimal(300), Decimal(200), Decimal(260)]
    assert [b.ratchet_kw for b in bills] == [Decimal(0), Decimal(240), Decimal(240)]


def test_first_cycle_energy_and_total_by_hand():
    # 31 days = 2,976 intervals at 25 kWh. 22 non-holiday weekdays (Sep 2 is a holiday) have
    # 24 on-peak intervals each = 528. The 300 kW and 295 kW intervals are both on-peak:
    # on-peak kWh = 528 * 25 + (300 - 100) / 4 + (295 - 100) / 4 = 13,298.75; off-peak = 61,200.
    # energy = 13,298.75 * 0.118 + 61,200 * 0.064 = 1,569.2525 + 3,916.80
    first = hand_bills()[0]
    assert first.kwh_on_peak == Decimal("13298.75")
    assert first.kwh_off_peak == Decimal("61200.00")
    assert first.energy_charge == Decimal("5486.05")
    assert first.customer_charge == Decimal("85.00")
    assert first.total == Decimal("10071.05")


def test_cycle_three_spans_the_fall_back_hour():
    # Oct 20 to Nov 20 is 31 days, and Nov 3 has 25 hours.
    series = hand_series()
    assert [c.hi - c.lo for c in series.cycles] == [2976, 2880, 2980]


def test_ratchet_premium_and_setter_by_hand():
    traced = trace_setters(hand_bills())
    assert [s.kind for s in traced] == ["peak", "ratchet", "peak"]
    assert [s.ratchet_premium for s in traced] == [Decimal(0), Decimal("600.00"), Decimal(0)]
    # (240 - 200) kW x $15 = $600; the ratchet is carried from cycle 1's 300 kW interval.
    assert traced[1].setter_cycle_id == "T01-2024-09-20"
    assert traced[1].setter_kw == Decimal(300)
    series = hand_series()
    assert traced[1].setter_ts == series.timestamp(series.index_of(traced[1].setter_ts))
    assert traced[1].setter_ts.tz_convert("America/Chicago").strftime("%Y-%m-%d %H:%M") == (
        "2024-09-04 14:00"
    )


def test_clipping_the_300_kw_setter_saves_exactly_27_dollars():
    tariff = default_tariff()
    series = hand_series(tariff)
    bills = bill_cycles(series.all_stats(), tariff)
    idx = series.index_of(bills[0].setter_ts)
    result = shave_interval(series, tariff, idx, 1, bills)
    assert result.total == Decimal("27.00") == Decimal(15) * (1 + Decimal("0.8"))
    assert [(s.read_date, s.saving) for s in result.savings] == [
        (dt.date(2024, 9, 20), Decimal("15.00")),
        (dt.date(2024, 10, 20), Decimal("12.00")),
    ]
    assert result.savings[1].billed_before == Decimal(240)
    assert result.savings[1].billed_after == Decimal("239.2")


def test_clipping_a_non_setter_changes_nothing():
    tariff = default_tariff()
    series = hand_series(tariff)
    bills = bill_cycles(series.all_stats(), tariff)
    idx = series.index_of(series.timestamp(5))  # an ordinary 100 kW interval
    assert shave_interval(series, tariff, idx, 1, bills).savings == []


def test_clip_leaves_energy_unchanged():
    tariff = default_tariff()
    series = hand_series(tariff)
    k = 0
    base = series.cycle_stats(k)
    idx = series.index_of(base.peak_ts)
    clipped = series.cycle_stats(k, clip=(idx, 25))
    assert clipped.kwh_on_units == base.kwh_on_units
    assert clipped.kwh_off_units == base.kwh_off_units
    assert clipped.peak_units == base.peak_units - 25


def test_short_cycle_energy_by_hand():
    # Two days, Tue 2024-07-09 to Thu 2024-07-11, flat 40 kW = 10 kWh per interval.
    # On-peak: 2 weekdays x 24 intervals = 48 -> 480 kWh; off-peak 144 intervals -> 1,440 kWh.
    # energy = 480 * 0.118 + 1,440 * 0.064 = 56.64 + 92.16 = 148.80; demand = 40 * 15 = 600.
    tariff = default_tariff()
    series = build_series(tariff, [dt.date(2024, 7, 9), dt.date(2024, 7, 11)], 40.0)
    (bill,) = bill_cycles(series.all_stats(), tariff)
    assert (bill.kwh_on_peak, bill.kwh_off_peak) == (Decimal(480), Decimal(1440))
    assert bill.energy_charge == Decimal("148.80")
    assert bill.demand_charge == Decimal("600.00")
    assert bill.total == Decimal("833.80")
    assert bill.load_factor == Decimal("1.0000")
    assert bill.hours == Decimal(48)


def test_load_factor_is_average_over_peak():
    tariff = default_tariff()
    # Flat 100 kW with one 200 kW interval in 96 intervals: average = (95*100 + 200) / 96.
    series = build_series(
        tariff, [dt.date(2024, 1, 10), dt.date(2024, 1, 11)], 100.0, {"2024-01-10 08:00": 200.0}
    )
    (bill,) = bill_cycles(series.all_stats(), tariff)
    assert bill.load_factor == (Decimal(9700) / 96 / 200).quantize(Decimal("0.0001"))


def test_ratchet_ignores_cycles_beyond_the_lookback():
    tariff = dataclasses.replace(default_tariff(), ratchet_lookback=2)
    summer = CycleStats(
        "T", dt.date(2024, 8, 1), dt.date(2024, 9, 1), 2976, 0, 0, 7500, None, 7500, None
    )
    # Build stats by hand: a 300 kW summer on-peak peak followed by three 100 kW cycles.
    ts = pd.Timestamp("2024-08-15 19:00", tz="UTC")
    stats = [dataclasses.replace(summer, peak_ts=ts, sop_ts=ts)]
    for month in (10, 11, 12):
        stats.append(
            CycleStats(
                "T",
                dt.date(2024, month - 1, 1),
                dt.date(2024, month, 1),
                2976,
                0,
                2500,
                2500,
                ts,
                0,
                None,
            )
        )
    bills = bill_cycles(stats, tariff)
    assert [b.ratchet_kw for b in bills] == [Decimal(0), Decimal(240), Decimal(240), Decimal(0)]


@settings(max_examples=40, deadline=None, derandomize=True)
@given(
    summer_peak=st.integers(min_value=200, max_value=400),
    gap=st.integers(min_value=1, max_value=10),
    binding=st.lists(st.booleans(), min_size=3, max_size=3),
    offsets=st.lists(st.integers(min_value=0, max_value=30), min_size=3, max_size=3),
)
def test_shave_matches_closed_form(summer_peak, gap, binding, offsets):
    """Clipping 1 kW from the binding setter saves the demand rate once in its own cycle and the
    ratchet percentage of it in every later cycle where the ratchet binds."""
    tariff = default_tariff()
    reads = [*HAND_READS, dt.date(2024, 12, 20), dt.date(2025, 1, 20)]
    ratchet = Decimal("0.8") * summer_peak
    spikes = {
        "2024-09-04 14:00": float(summer_peak),
        "2024-09-05 14:00": float(summer_peak - gap),
    }
    winter_days = ["2024-10-02 21:00", "2024-11-05 20:00", "2024-12-04 21:00", "2025-01-08 21:00"]
    later = []
    for day, bound, offset in zip(winter_days, [*binding, True], [*offsets, 0], strict=True):
        # Clearly below the ratchet after the clip, or clearly above the summer peak.
        peak = int(ratchet) - 3 - offset if bound else summer_peak + 1 + offset
        spikes[day] = float(max(peak, 101))
        later.append(bound)
    series = build_series(tariff, reads, 100.0, spikes)
    bills = bill_cycles(series.all_stats(), tariff)
    idx = series.index_of(bills[0].setter_ts)
    result = shave_interval(series, tariff, idx, 1, bills)
    expected = Decimal(15) + Decimal("12.00") * sum(1 for b in later if b)
    assert result.total == expected


@pytest.mark.parametrize("clip", [0, -1])
def test_shave_rejects_non_positive_clip(clip):
    tariff = default_tariff()
    series = hand_series(tariff)
    with pytest.raises(ValueError):
        shave_interval(series, tariff, 0, clip)
