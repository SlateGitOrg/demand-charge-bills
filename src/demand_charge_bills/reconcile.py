"""Compare the engine's bills with utility bills and name the determinant that differs.

Point it at real utility bills in the CSV layout of `UTILITY_COLUMNS`. The committed fixtures in
`data/bills/` are generated from the engine's own bills with one planted error, so they show the
workflow but cannot show that the engine agrees with a utility.
"""

from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .billing import Bill

THRESHOLD = Decimal("1.00")
KW_TOLERANCE = Decimal("0.005")
KWH_TOLERANCE = Decimal("0.005")

UTILITY_COLUMNS = (
    "store_id",
    "read_date",
    "kwh_on_peak",
    "kwh_off_peak",
    "billed_demand_kw",
    "energy_charge",
    "demand_charge",
    "customer_charge",
    "total",
)


@dataclass(frozen=True)
class UtilityBill:
    store: str
    read_date: dt.date
    kwh_on_peak: Decimal
    kwh_off_peak: Decimal
    billed_demand_kw: Decimal
    energy_charge: Decimal
    demand_charge: Decimal
    customer_charge: Decimal
    total: Decimal


@dataclass(frozen=True)
class Difference:
    determinant: str
    engine: Decimal
    utility: Decimal


@dataclass(frozen=True)
class Finding:
    store: str
    read_date: dt.date
    engine_total: Decimal
    utility_total: Decimal
    differences: list[Difference]

    @property
    def amount(self) -> Decimal:
        return self.utility_total - self.engine_total

    @property
    def determinants(self) -> list[str]:
        return [d.determinant for d in self.differences]


def load_utility_bills(directory: str | Path) -> list[UtilityBill]:
    """Read every CSV in a directory, in file-name order."""
    files = sorted(Path(directory).glob("*.csv"))
    if not files:
        raise FileNotFoundError(f"no utility bill CSV files in {directory}")
    bills: list[UtilityBill] = []
    for path in files:
        with open(path, newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != UTILITY_COLUMNS:
                raise ValueError(f"{path.name}: expected columns {', '.join(UTILITY_COLUMNS)}")
            for row in reader:
                bills.append(
                    UtilityBill(
                        store=row["store_id"],
                        read_date=dt.date.fromisoformat(row["read_date"]),
                        kwh_on_peak=Decimal(row["kwh_on_peak"]),
                        kwh_off_peak=Decimal(row["kwh_off_peak"]),
                        billed_demand_kw=Decimal(row["billed_demand_kw"]),
                        energy_charge=Decimal(row["energy_charge"]),
                        demand_charge=Decimal(row["demand_charge"]),
                        customer_charge=Decimal(row["customer_charge"]),
                        total=Decimal(row["total"]),
                    )
                )
    return bills


def write_utility_bills(path: str | Path, bills: list[UtilityBill]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(UTILITY_COLUMNS)
        for b in bills:
            writer.writerow(
                [
                    b.store,
                    b.read_date.isoformat(),
                    f"{b.kwh_on_peak:.2f}",
                    f"{b.kwh_off_peak:.2f}",
                    f"{b.billed_demand_kw:.3f}",
                    f"{b.energy_charge:.2f}",
                    f"{b.demand_charge:.2f}",
                    f"{b.customer_charge:.2f}",
                    f"{b.total:.2f}",
                ]
            )


def utility_bill_from(bill: Bill) -> UtilityBill:
    """The utility's bill for a cycle when it agrees with the engine."""
    return UtilityBill(
        store=bill.store,
        read_date=bill.read_date,
        kwh_on_peak=bill.kwh_on_peak,
        kwh_off_peak=bill.kwh_off_peak,
        billed_demand_kw=bill.billed_kw,
        energy_charge=bill.energy_charge,
        demand_charge=bill.demand_charge,
        customer_charge=bill.customer_charge,
        total=bill.total,
    )


def _differences(engine: Bill, utility: UtilityBill) -> list[Difference]:
    """Billing determinants that differ, in the order a billing analyst checks them."""
    checks = (
        ("billed_demand_kw", engine.billed_kw, utility.billed_demand_kw, KW_TOLERANCE),
        ("on_peak_kwh", engine.kwh_on_peak, utility.kwh_on_peak, KWH_TOLERANCE),
        ("off_peak_kwh", engine.kwh_off_peak, utility.kwh_off_peak, KWH_TOLERANCE),
        ("customer_charge", engine.customer_charge, utility.customer_charge, Decimal(0)),
    )
    found = [
        Difference(name, mine, theirs)
        for name, mine, theirs, tolerance in checks
        if abs(mine - theirs) > tolerance
    ]
    if not found:
        # Same quantities, different dollars: the rate applied differs.
        if abs(engine.demand_charge - utility.demand_charge) > THRESHOLD:
            found.append(Difference("demand_rate", engine.demand_charge, utility.demand_charge))
        if abs(engine.energy_charge - utility.energy_charge) > THRESHOLD:
            found.append(Difference("energy_rate", engine.energy_charge, utility.energy_charge))
    if not found:
        # Components agree and the rates agree within the threshold, but the total does not.
        found.append(Difference("total", engine.total, utility.total))
    return found


def reconcile(
    engine_bills: list[Bill], utility_bills: list[UtilityBill], threshold: Decimal = THRESHOLD
) -> list[Finding]:
    """Flag bills whose total differs by more than `threshold` dollars.

    A utility bill with no matching engine cycle is flagged with the determinant
    "unmatched_cycle", and an engine cycle with no utility bill with "missing_utility_bill".
    When the quantities and charges agree but the total does not, the determinant is "total".
    """
    by_key = {(b.store, b.read_date): b for b in engine_bills}
    findings: list[Finding] = []
    for utility in utility_bills:
        engine = by_key.get((utility.store, utility.read_date))
        if engine is None:
            findings.append(
                Finding(
                    utility.store,
                    utility.read_date,
                    Decimal(0),
                    utility.total,
                    [Difference("unmatched_cycle", Decimal(0), utility.total)],
                )
            )
            continue
        if abs(utility.total - engine.total) > threshold:
            findings.append(
                Finding(
                    utility.store,
                    utility.read_date,
                    engine.total,
                    utility.total,
                    _differences(engine, utility),
                )
            )
    seen = {(u.store, u.read_date) for u in utility_bills}
    for engine in engine_bills:
        if (engine.store, engine.read_date) not in seen:
            findings.append(
                Finding(
                    engine.store,
                    engine.read_date,
                    engine.total,
                    Decimal(0),
                    [Difference("missing_utility_bill", engine.total, Decimal(0))],
                )
            )
    return sorted(findings, key=lambda f: (f.store, f.read_date))
