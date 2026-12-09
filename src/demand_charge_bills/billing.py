"""Bill arithmetic over per-cycle summaries. Pure functions; money and kW are exact Decimals.

Interval energy is carried as an integer count of hundredths of a kWh ("units"). One
interval's kW is kWh x 4, so one unit is 0.04 kW and 25 units are exactly 1 kW.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd

from .tariff import Tariff

UNITS_PER_KW = 25
CENT = Decimal("0.01")


def kw_from_units(units: int) -> Decimal:
    """kW of an interval holding `units` hundredths of a kWh."""
    return Decimal(units) / UNITS_PER_KW


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CycleStats:
    """What the bill needs to know about one billing cycle of one store."""

    store: str
    start_date: dt.date
    read_date: dt.date
    n_intervals: int
    kwh_on_units: int
    kwh_off_units: int
    peak_units: int
    peak_ts: pd.Timestamp  # interval start, UTC
    sop_units: int  # highest summer on-peak interval, 0 when the cycle has none
    sop_ts: pd.Timestamp | None

    @property
    def cycle_id(self) -> str:
        return f"{self.store}-{self.read_date.isoformat()}"


@dataclass(frozen=True)
class Bill:
    store: str
    cycle_id: str
    start_date: dt.date
    read_date: dt.date
    hours: Decimal
    kwh_on_peak: Decimal
    kwh_off_peak: Decimal
    kwh_total: Decimal
    peak_kw: Decimal
    summer_on_peak_kw: Decimal
    ratchet_kw: Decimal
    billed_kw: Decimal
    ratchet_binds: bool
    setter_ts: pd.Timestamp  # interval start, UTC
    setter_cycle_id: str
    setter_kw: Decimal
    energy_charge: Decimal
    demand_charge: Decimal
    customer_charge: Decimal
    total: Decimal
    ratchet_premium: Decimal
    load_factor: Decimal

    @property
    def days(self) -> int:
        return (self.read_date - self.start_date).days


def bill_cycles(stats: list[CycleStats], tariff: Tariff) -> list[Bill]:
    """Bill consecutive cycles of one store, oldest first.

    Ratchet demand is the ratchet fraction times the highest summer on-peak interval in the
    preceding `ratchet_lookback` cycles. Only cycles that exist count, so a young store has a
    short history rather than an error. Ties go to the earliest cycle.
    """
    bills: list[Bill] = []
    fraction = tariff.ratchet_fraction
    for i, cur in enumerate(stats):
        source: CycleStats | None = None
        for prior in stats[max(0, i - tariff.ratchet_lookback) : i]:
            if prior.sop_ts is None:
                continue
            if source is None or prior.sop_units > source.sop_units:
                source = prior
        peak_kw = kw_from_units(cur.peak_units)
        ratchet_kw = fraction * kw_from_units(source.sop_units) if source else Decimal(0)
        binds = ratchet_kw > peak_kw
        billed_kw = ratchet_kw if binds else peak_kw
        if binds and source is not None and source.sop_ts is not None:
            setter_ts, setter_cycle, setter_kw = (
                source.sop_ts,
                source.cycle_id,
                kw_from_units(source.sop_units),
            )
        else:
            setter_ts, setter_cycle, setter_kw = cur.peak_ts, cur.cycle_id, peak_kw

        kwh_on = Decimal(cur.kwh_on_units) / 100
        kwh_off = Decimal(cur.kwh_off_units) / 100
        energy = cents(
            kwh_on * tariff.energy_rates["on_peak"] + kwh_off * tariff.energy_rates["off_peak"]
        )
        demand = cents(billed_kw * tariff.demand_rate)
        customer = cents(tariff.customer_charge)
        total_units = cur.kwh_on_units + cur.kwh_off_units
        load_factor = (
            (Decimal(total_units) / (cur.n_intervals * cur.peak_units)).quantize(Decimal("0.0001"))
            if cur.peak_units
            else Decimal(0)
        )
        bills.append(
            Bill(
                store=cur.store,
                cycle_id=cur.cycle_id,
                start_date=cur.start_date,
                read_date=cur.read_date,
                hours=Decimal(cur.n_intervals) / 4,
                kwh_on_peak=kwh_on,
                kwh_off_peak=kwh_off,
                kwh_total=kwh_on + kwh_off,
                peak_kw=peak_kw,
                summer_on_peak_kw=kw_from_units(cur.sop_units),
                ratchet_kw=ratchet_kw,
                billed_kw=billed_kw,
                ratchet_binds=binds,
                setter_ts=setter_ts,
                setter_cycle_id=setter_cycle,
                setter_kw=setter_kw,
                energy_charge=energy,
                demand_charge=demand,
                customer_charge=customer,
                total=energy + demand + customer,
                ratchet_premium=cents((billed_kw - peak_kw) * tariff.demand_rate),
                load_factor=load_factor,
            )
        )
    return bills
