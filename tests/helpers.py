"""Small hand-built meter series for exact, hand-computable tests."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from demand_charge_bills.billing import bill_cycles
from demand_charge_bills.meter import StoreSeries
from demand_charge_bills.tariff import Tariff, load_tariff

ROOT = Path(__file__).resolve().parents[1]
TARIFF_PATH = ROOT / "tariff.yaml"


def default_tariff() -> Tariff:
    return load_tariff(TARIFF_PATH)


def build_series(
    tariff: Tariff,
    reads: list[dt.date],
    base_kw: float,
    spikes: dict[str, float] | None = None,
    store: str = "T01",
) -> StoreSeries:
    """Constant `base_kw` load from the first to the last read, with kW overrides at local times.

    `spikes` maps a local wall-clock interval start such as "2024-09-04 14:00" to its kW.
    """
    tz = tariff.tz
    start = pd.Timestamp(reads[0]).tz_localize(tz).tz_convert("UTC")
    end = pd.Timestamp(reads[-1]).tz_localize(tz).tz_convert("UTC")
    index = pd.date_range(start, end, freq="15min", inclusive="left").as_unit("ns")
    units = np.full(len(index), int(round(base_kw * 25)), dtype=np.int64)
    local = index.tz_convert(tz).tz_localize(None)
    for label, kw in (spikes or {}).items():
        position = local.get_loc(pd.Timestamp(label))
        units[position] = int(round(kw * 25))
    return StoreSeries(store, index.tz_localize(None).to_numpy(), units, reads, tariff)


HAND_READS = [
    dt.date(2024, 8, 20),
    dt.date(2024, 9, 20),
    dt.date(2024, 10, 20),
    dt.date(2024, 11, 20),
]
HAND_SPIKES = {
    "2024-09-04 14:00": 300.0,  # summer weekday on-peak: sets cycle 1 and the ratchet
    "2024-09-05 14:00": 295.0,  # second-highest interval of cycle 1
    "2024-10-02 21:00": 200.0,  # cycle 2 peak, off-peak hour
    "2024-11-05 20:00": 260.0,  # cycle 3 peak
}


def hand_series(tariff: Tariff | None = None) -> StoreSeries:
    return build_series(tariff or default_tariff(), HAND_READS, 100.0, HAND_SPIKES)


def hand_bills(tariff: Tariff | None = None):
    tariff = tariff or default_tariff()
    return bill_cycles(hand_series(tariff).all_stats(), tariff)


def dec(value: str) -> Decimal:
    return Decimal(value)
