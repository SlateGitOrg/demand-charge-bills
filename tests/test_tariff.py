from __future__ import annotations

import copy
import datetime as dt
from decimal import Decimal

import pandas as pd
import pytest
import yaml

from demand_charge_bills.tariff import TariffError, load_tariff, parse_tariff

from .helpers import TARIFF_PATH


def raw() -> dict:
    return yaml.safe_load(TARIFF_PATH.read_text(encoding="utf-8"))


def test_shipped_tariff_loads(tariff):
    assert tariff.timezone == "America/Chicago"
    assert tariff.demand_rate == Decimal("15.00")
    assert tariff.ratchet_fraction == Decimal("0.8")
    assert tariff.ratchet_lookback == 11
    assert tariff.summer_months == frozenset({6, 7, 8, 9})
    assert tariff.on_peak_start == 12 * 60 and tariff.on_peak_end == 18 * 60
    assert dt.date(2024, 7, 4) in tariff.holidays


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        ("2024-07-16 12:00", True),  # Tuesday, first on-peak interval
        ("2024-07-16 17:45", True),  # last on-peak interval
        ("2024-07-16 18:00", False),  # window is half-open
        ("2024-07-16 11:45", False),
        ("2024-07-20 14:00", False),  # Saturday
        ("2024-07-04 14:00", False),  # holiday
        ("2024-01-16 14:00", False),  # winter weekday
        ("2024-09-30 14:00", True),  # September is summer
        ("2024-10-01 14:00", False),
    ],
)
def test_on_peak_mask(tariff, stamp, expected):
    mask = tariff.on_peak_mask(pd.DatetimeIndex([pd.Timestamp(stamp)]))
    assert bool(mask[0]) is expected


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.pop("demand_rate"),
        lambda r: r.update(ratchet_percent=120),
        lambda r: r.update(ratchet_percent=-1),
        lambda r: r.update(ratchet_lookback=-3),
        lambda r: r.update(ratchet_lookback=2.5),
        lambda r: r.update(timezone="Mars/Olympus"),
        lambda r: r.update(summer_months=[6, 13]),
        lambda r: r.update(summer_months=[]),
        lambda r: r.update(on_peak={"start": "18:00", "end": "12:00"}),
        lambda r: r.update(on_peak={"start": "noon", "end": "18:00"}),
        lambda r: r.update(energy_rates={"on_peak": 0.1}),
        lambda r: r.update(energy_rates={"on_peak": 0.1, "off_peak": -0.01}),
        lambda r: r.update(demand_rate=0),
        lambda r: r.update(holidays=["not-a-date"]),
    ],
)
def test_invalid_tariffs_are_rejected(mutate):
    data = copy.deepcopy(raw())
    mutate(data)
    with pytest.raises(TariffError):
        parse_tariff(data)


def test_missing_file_and_bad_yaml(tmp_path):
    with pytest.raises(TariffError, match="not found"):
        load_tariff(tmp_path / "absent.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed", encoding="utf-8")
    with pytest.raises(TariffError, match="not valid YAML"):
        load_tariff(bad)
