"""Trace each bill to the 15-minute interval that set its billed demand."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

from .billing import Bill


@dataclass(frozen=True)
class Setter:
    store: str
    cycle_id: str
    read_date: dt.date
    kind: str  # "peak": set in its own cycle; "ratchet": carried from an earlier cycle
    setter_ts: pd.Timestamp
    setter_cycle_id: str
    setter_kw: Decimal
    peak_kw: Decimal
    billed_kw: Decimal
    ratchet_premium: Decimal


def trace_setters(bills: list[Bill]) -> list[Setter]:
    """One row per bill: the interval that set billed demand and the ratchet premium.

    The premium is (billed kW - actual peak kW) x demand rate, the money paid for demand the
    store did not use in that cycle.
    """
    return [
        Setter(
            store=b.store,
            cycle_id=b.cycle_id,
            read_date=b.read_date,
            kind="ratchet" if b.ratchet_binds else "peak",
            setter_ts=b.setter_ts,
            setter_cycle_id=b.setter_cycle_id,
            setter_kw=b.setter_kw,
            peak_kw=b.peak_kw,
            billed_kw=b.billed_kw,
            ratchet_premium=b.ratchet_premium,
        )
        for b in bills
    ]
