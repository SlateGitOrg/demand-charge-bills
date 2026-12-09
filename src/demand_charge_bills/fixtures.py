"""Utility bill fixtures: the engine's bills as the utility would print them, plus one error.

These fixtures are derived from the engine's own bills, with the S07 row edited. They are a
demo of the reconcile workflow, not independent utility data: every other bill matches because
it is a copy. The independent check is `tests/test_reconcile.py`, which reconciles three
hand-keyed bills against the engine.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from pathlib import Path

from .billing import Bill, cents
from .generator import UTILITY_ERROR_READ, UTILITY_ERROR_STORE
from .reconcile import UtilityBill, utility_bill_from, write_utility_bills
from .tariff import Tariff

OVERSTATEMENT = Decimal("1.10")


def build_utility_bills(bills: list[Bill], tariff: Tariff) -> list[UtilityBill]:
    """One utility bill per engine bill; the planted one bills demand 10% above the meter peak."""
    out = []
    for bill in bills:
        utility = utility_bill_from(bill)
        if bill.store == UTILITY_ERROR_STORE and bill.read_date == UTILITY_ERROR_READ:
            billed = (bill.peak_kw * OVERSTATEMENT).quantize(Decimal("0.001"))
            demand = cents(billed * tariff.demand_rate)
            utility = dataclasses.replace(
                utility,
                billed_demand_kw=billed,
                demand_charge=demand,
                total=utility.energy_charge + demand + utility.customer_charge,
            )
        out.append(utility)
    return out


def write_fixtures(directory: str | Path, bills: list[Bill], tariff: Tariff) -> list[Path]:
    """Write one CSV per store into `directory`."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    utility = build_utility_bills(bills, tariff)
    paths = []
    for store in sorted({u.store for u in utility}):
        path = directory / f"{store}.csv"
        write_utility_bills(path, [u for u in utility if u.store == store])
        paths.append(path)
    return paths
