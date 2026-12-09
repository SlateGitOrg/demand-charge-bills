"""The tariff: time-of-use periods, rates, demand ratchet. Loaded from YAML and validated."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import yaml

PERIODS = ("on_peak", "off_peak")


class TariffError(ValueError):
    """The tariff file is missing a field or holds an invalid value."""


@dataclass(frozen=True)
class Tariff:
    name: str
    timezone: str
    summer_months: frozenset[int]
    on_peak_start: int  # minutes after local midnight, inclusive
    on_peak_end: int  # minutes after local midnight, exclusive
    holidays: frozenset[dt.date]
    energy_rates: dict[str, Decimal]
    demand_rate: Decimal
    ratchet_percent: Decimal
    ratchet_lookback: int
    customer_charge: Decimal

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def ratchet_fraction(self) -> Decimal:
        return self.ratchet_percent / Decimal(100)

    def on_peak_mask(self, local: pd.DatetimeIndex) -> np.ndarray:
        """True where the interval starting at this local wall-clock time is on-peak."""
        months = np.asarray(local.month)
        minutes = np.asarray(local.hour) * 60 + np.asarray(local.minute)
        weekday = np.asarray(local.day_of_week) < 5
        days = np.asarray(local.normalize().values, dtype="datetime64[D]")
        holiday_days = np.array(sorted(self.holidays), dtype="datetime64[D]")
        is_holiday = np.isin(days, holiday_days)
        return (
            np.isin(months, sorted(self.summer_months))
            & weekday
            & ~is_holiday
            & (minutes >= self.on_peak_start)
            & (minutes < self.on_peak_end)
        )


def _minutes(value: object, field: str) -> int:
    try:
        hours, minutes = str(value).split(":")
        total = int(hours) * 60 + int(minutes)
    except ValueError as exc:
        raise TariffError(f"{field} must look like HH:MM, got {value!r}") from exc
    if not 0 <= total <= 24 * 60:
        raise TariffError(f"{field} is outside 00:00-24:00: {value!r}")
    return total


def _decimal(value: object, field: str, *, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise TariffError(f"{field} must be a number")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise TariffError(f"{field} must be a number, got {value!r}") from exc
    if number < 0 or (number == 0 and not allow_zero):
        raise TariffError(f"{field} must be positive, got {value!r}")
    return number


def _date(value: object) -> dt.date:
    if isinstance(value, dt.datetime):
        raise TariffError(f"holiday must be a date, got {value!r}")
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise TariffError(f"holiday must be an ISO date, got {value!r}") from exc


def parse_tariff(raw: object) -> Tariff:
    """Validate a parsed YAML mapping and build a Tariff."""
    if not isinstance(raw, dict):
        raise TariffError("tariff file must hold a mapping")
    required = (
        "name",
        "timezone",
        "summer_months",
        "on_peak",
        "energy_rates",
        "demand_rate",
        "ratchet_percent",
        "ratchet_lookback",
        "customer_charge",
    )
    missing = [key for key in required if key not in raw]
    if missing:
        raise TariffError("missing tariff fields: " + ", ".join(missing))

    timezone = str(raw["timezone"])
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise TariffError(f"unknown timezone {timezone!r}") from exc

    months = raw["summer_months"]
    if (
        not isinstance(months, list)
        or not months
        or not all(isinstance(m, int) and 1 <= m <= 12 for m in months)
    ):
        raise TariffError("summer_months must be a non-empty list of month numbers 1-12")

    window = raw["on_peak"]
    if not isinstance(window, dict) or "start" not in window or "end" not in window:
        raise TariffError("on_peak needs start and end")
    start = _minutes(window["start"], "on_peak.start")
    end = _minutes(window["end"], "on_peak.end")
    if start >= end:
        raise TariffError("on_peak.start must be earlier than on_peak.end")

    rates = raw["energy_rates"]
    if not isinstance(rates, dict) or set(rates) != set(PERIODS):
        raise TariffError("energy_rates needs exactly: " + ", ".join(PERIODS))
    energy_rates = {p: _decimal(rates[p], f"energy_rates.{p}") for p in PERIODS}

    percent = _decimal(raw["ratchet_percent"], "ratchet_percent", allow_zero=True)
    if percent > 100:
        raise TariffError("ratchet_percent must be between 0 and 100")
    lookback = raw["ratchet_lookback"]
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 0:
        raise TariffError("ratchet_lookback must be a non-negative integer")

    holidays = frozenset(_date(d) for d in (raw.get("holidays") or []))
    return Tariff(
        name=str(raw["name"]),
        timezone=timezone,
        summer_months=frozenset(months),
        on_peak_start=start,
        on_peak_end=end,
        holidays=holidays,
        energy_rates=energy_rates,
        demand_rate=_decimal(raw["demand_rate"], "demand_rate"),
        ratchet_percent=percent,
        ratchet_lookback=lookback,
        customer_charge=_decimal(raw["customer_charge"], "customer_charge", allow_zero=True),
    )


def load_tariff(path: str | Path) -> Tariff:
    """Read and validate a tariff YAML file."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except FileNotFoundError as exc:
        raise TariffError(f"tariff file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise TariffError(f"tariff file is not valid YAML: {exc}") from exc
    return parse_tariff(raw)
