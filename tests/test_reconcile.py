from __future__ import annotations

import dataclasses
import datetime as dt
from decimal import Decimal

import pytest

from demand_charge_bills.fixtures import build_utility_bills, write_fixtures
from demand_charge_bills.reconcile import (
    UtilityBill,
    load_utility_bills,
    reconcile,
    utility_bill_from,
    write_utility_bills,
)

from .helpers import hand_bills


@pytest.fixture(scope="module")
def utility(engine):
    return build_utility_bills(engine.all_bills(), engine.tariff)


def test_reconcile_flags_exactly_the_s07_bill_and_names_billed_demand(engine, utility):
    findings = reconcile(engine.all_bills(), utility)
    assert [(f.store, f.read_date) for f in findings] == [("S07", dt.date(2024, 9, 12))]
    finding = findings[0]
    assert finding.determinants == ["billed_demand_kw"]
    assert finding.differences[0].utility == finding.differences[0].engine * Decimal("1.1")
    assert finding.amount == Decimal(finding.differences[0].engine) * Decimal("0.1") * 15


def test_the_planted_bill_really_is_10_percent_above_the_meter_peak(engine):
    bill = next(b for b in engine.bills("S07") if b.read_date == dt.date(2024, 9, 12))
    assert not bill.ratchet_binds  # billed demand is the meter peak
    assert bill.billed_kw == bill.peak_kw


def test_committed_fixtures_equal_a_fresh_build(engine, repo_root, tmp_path):
    write_fixtures(tmp_path, engine.all_bills(), engine.tariff)
    committed = sorted((repo_root / "data" / "bills").glob("*.csv"))
    fresh = sorted(tmp_path.glob("*.csv"))
    assert [p.name for p in committed] == [p.name for p in fresh] != []
    for a, b in zip(committed, fresh, strict=True):
        assert a.read_text() == b.read_text(), a.name


def test_difference_under_a_dollar_is_not_flagged(engine, utility):
    bills = engine.all_bills()
    nudged = [
        dataclasses.replace(u, total=u.total + Decimal("0.99")) if i == 3 else u
        for i, u in enumerate(utility)
    ]
    assert len(reconcile(bills, nudged)) == 1  # only the planted S07 bill
    over = [
        dataclasses.replace(
            u, total=u.total + Decimal("1.50"), customer_charge=u.customer_charge + Decimal("1.50")
        )
        if i == 3
        else u
        for i, u in enumerate(utility)
    ]
    findings = reconcile(bills, over)
    assert len(findings) == 2
    assert findings[0].determinants == ["customer_charge"]


def test_energy_quantity_difference_is_named(engine, utility):
    bills = engine.all_bills()
    changed = [
        dataclasses.replace(
            u,
            kwh_on_peak=u.kwh_on_peak + 500,
            energy_charge=u.energy_charge + Decimal("59.00"),
            total=u.total + Decimal("59.00"),
        )
        if i == 40
        else u
        for i, u in enumerate(utility)
    ]
    finding = next(f for f in reconcile(bills, changed) if f.store != "S07")
    assert finding.determinants == ["on_peak_kwh"]


def test_rate_difference_with_equal_quantities_is_reported_as_a_rate(engine, utility):
    bills = engine.all_bills()
    changed = [
        dataclasses.replace(
            u,
            demand_charge=u.demand_charge + Decimal("40.00"),
            total=u.total + Decimal("40.00"),
        )
        if i == 10
        else u
        for i, u in enumerate(utility)
    ]
    finding = next(f for f in reconcile(bills, changed) if f.store != "S07")
    assert finding.determinants == ["demand_rate"]


def test_utility_bill_for_an_unknown_cycle_is_flagged(engine, utility):
    stray = dataclasses.replace(utility[0], read_date=dt.date(2031, 1, 1))
    findings = reconcile(engine.all_bills(), [stray])
    assert [f for f in findings if f.read_date == dt.date(2031, 1, 1)][0].determinants == [
        "unmatched_cycle"
    ]


def test_engine_cycle_without_a_utility_bill_is_flagged(engine, utility):
    short = [u for u in utility if (u.store, u.read_date) != ("S01", utility[0].read_date)]
    findings = reconcile(engine.all_bills(), short)
    missing = [f for f in findings if f.determinants == ["missing_utility_bill"]]
    assert [(f.store, f.read_date) for f in missing] == [("S01", utility[0].read_date)]
    assert missing[0].engine_total > 0 and missing[0].utility_total == 0


def test_a_total_that_differs_alone_names_the_total(engine, utility):
    bills = engine.all_bills()
    changed = [
        dataclasses.replace(u, total=u.total + Decimal("5.00")) if i == 3 else u
        for i, u in enumerate(utility)
    ]
    finding = next(f for f in reconcile(bills, changed) if f.store != "S07")
    assert finding.determinants == ["total"]
    assert finding.amount == Decimal("5.00")


def test_utility_files_round_trip(engine, tmp_path):
    bills = [utility_bill_from(b) for b in engine.bills("S02")[:5]]
    write_utility_bills(tmp_path / "S02.csv", bills)
    assert load_utility_bills(tmp_path) == bills


def test_bad_utility_files_are_rejected(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_utility_bills(tmp_path)
    (tmp_path / "x.csv").write_text("store_id,read_date\nS01,2024-01-01\n")
    with pytest.raises(ValueError, match="expected columns"):
        load_utility_bills(tmp_path)


# Utility bills keyed in by hand from the three-cycle hand fixture (see test_billing_hand.py),
# not produced by the engine. Cycle 2 still has 7 summer weekdays (Sep 20-30) of on-peak load:
# 7 x 24 intervals x 25 kWh = 4,200 on-peak kWh of the 72,025 kWh (2,880 x 25 + 25 for the
# 200 kW interval); cycle 3 is 2,980 intervals (fall-back day) x 25 kWh + 40 for the 260 kW one.
HAND_UTILITY_BILLS = [
    ("2024-09-20", "13298.75", "61200.00", "300.000", "5486.05", "4500.00", "10071.05"),
    ("2024-10-20", "4200.00", "67825.00", "240.000", "4836.40", "3600.00", "8521.40"),
    ("2024-11-20", "0.00", "74540.00", "260.000", "4770.56", "3900.00", "8755.56"),
]


def _hand_keyed():
    return [
        UtilityBill(
            store="T01",
            read_date=dt.date.fromisoformat(read),
            kwh_on_peak=Decimal(on),
            kwh_off_peak=Decimal(off),
            billed_demand_kw=Decimal(kw),
            energy_charge=Decimal(energy),
            demand_charge=Decimal(demand),
            customer_charge=Decimal("85.00"),
            total=Decimal(total),
        )
        for read, on, off, kw, energy, demand, total in HAND_UTILITY_BILLS
    ]


def test_independently_keyed_utility_bills_agree_with_the_engine():
    assert reconcile(hand_bills(), _hand_keyed()) == []


def test_a_hand_keyed_bill_with_a_wrong_demand_is_flagged():
    keyed = _hand_keyed()
    keyed[1] = dataclasses.replace(
        keyed[1],
        billed_demand_kw=Decimal("200.000"),
        demand_charge=Decimal("3000.00"),
        total=Decimal("7921.40"),
    )
    findings = reconcile(hand_bills(), keyed)
    assert [(f.read_date, f.determinants) for f in findings] == [
        (dt.date(2024, 10, 20), ["billed_demand_kw"])
    ]
