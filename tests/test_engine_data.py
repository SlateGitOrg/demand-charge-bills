"""Billing invariants and planted-pattern recovery on the full generated data set."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from demand_charge_bills.setters import trace_setters


def all_bills(engine):
    return engine.all_bills()


def test_billed_demand_is_never_below_actual_peak(engine):
    bills = all_bills(engine)
    assert len(bills) > 250
    assert all(b.billed_kw >= b.peak_kw for b in bills)


def test_ratchet_binds_only_when_ratchet_exceeds_peak(engine):
    for b in all_bills(engine):
        assert b.ratchet_binds == (b.ratchet_kw > b.peak_kw)
        assert b.billed_kw == max(b.peak_kw, b.ratchet_kw)
    assert sum(b.ratchet_binds for b in all_bills(engine)) > 20


def test_ratchet_demand_matches_a_brute_force_recomputation(engine):
    tariff = engine.tariff
    for store in engine.stores():
        stats = engine.stats(store)
        for i, bill in enumerate(engine.bills(store)):
            window = [s.sop_units for s in stats[max(0, i - 11) : i] if s.sop_ts is not None]
            expected = Decimal("0.8") * Decimal(max(window)) / 25 if window else Decimal(0)
            assert bill.ratchet_kw == expected, (store, bill.read_date)
        assert tariff.ratchet_lookback == 11


def test_charges_add_up(engine):
    for b in all_bills(engine):
        assert b.total == b.energy_charge + b.demand_charge + b.customer_charge
        assert b.demand_charge == (b.billed_kw * Decimal("15")).quantize(Decimal("0.01"))
        assert b.kwh_total == b.kwh_on_peak + b.kwh_off_peak
        assert 0 < b.load_factor <= 1


def test_summer_on_peak_energy_only_in_summer_months(engine):
    for b in engine.bills("S01"):
        if b.kwh_on_peak > 0:
            assert b.start_date.month in (5, 6, 7, 8, 9)  # a cycle can start in May and enter June


def test_s03_every_ratchet_bound_cycle_after_the_spike_is_set_by_the_spike(engine):
    bills = engine.bills("S03")
    tz = engine.tariff.tz
    spike_cycle = next(
        i for i, b in enumerate(bills) if b.start_date <= dt.date(2024, 7, 16) < b.read_date
    )
    after = bills[spike_cycle + 1 : spike_cycle + 12]
    assert len(after) == 11
    bound = [b for b in after if b.ratchet_binds]
    assert len(bound) == 11
    for b in bound:
        local = b.setter_ts.tz_convert(tz)
        assert local.date() == dt.date(2024, 7, 16)
        assert 15 <= local.hour < 16
        assert b.setter_cycle_id == bills[spike_cycle].cycle_id
    # The spike cycle itself is billed on the spike.
    assert bills[spike_cycle].setter_ts.tz_convert(tz).hour == 15
    assert bills[spike_cycle].peak_kw > 330


def test_s03_ratchet_premium_total_to_the_cent(engine):
    bills = engine.bills("S03")
    spike_cycle = next(
        i for i, b in enumerate(bills) if b.start_date <= dt.date(2024, 7, 16) < b.read_date
    )
    after = bills[spike_cycle + 1 : spike_cycle + 12]
    premium = sum((s.ratchet_premium for s in trace_setters(after)), Decimal(0))
    expected = sum(((b.billed_kw - b.peak_kw) * Decimal("15.00") for b in after), Decimal(0))
    assert premium == expected.quantize(Decimal("0.01"))
    assert premium > Decimal(5000)


def test_the_twelfth_cycle_after_the_spike_is_free_of_it(engine):
    bills = engine.bills("S03")
    spike_cycle = next(
        i for i, b in enumerate(bills) if b.start_date <= dt.date(2024, 7, 16) < b.read_date
    )
    twelfth = bills[spike_cycle + 12]
    assert twelfth.setter_cycle_id != bills[spike_cycle].cycle_id


def test_s05_first_bills_use_only_the_cycles_since_opening(engine):
    bills = engine.bills("S05")
    stats = engine.stats("S05")
    assert bills[0].start_date == dt.date(2024, 3, 1)
    assert bills[0].ratchet_kw == 0 and not bills[0].ratchet_binds
    # Cycle 4 (index 3) holds the first summer day; nothing before it can feed a ratchet.
    first_summer = next(i for i, s in enumerate(stats) if s.sop_ts is not None)
    assert all(b.ratchet_kw == 0 for b in bills[: first_summer + 1])
    assert (
        bills[first_summer + 1].ratchet_kw
        == Decimal("0.8") * Decimal(stats[first_summer].sop_units) / 25
    )
    assert len(bills) < len(engine.bills("S01"))


def test_every_store_has_a_bill_for_each_read_period(engine):
    from demand_charge_bills.meter import read_dates

    for store in engine.stores():
        reads = read_dates(engine.con, store)
        assert len(engine.bills(store)) == len(reads) - 1


def test_unknown_store_is_an_error(engine):
    with pytest.raises(KeyError, match="unknown store"):
        engine.bills("S99")
