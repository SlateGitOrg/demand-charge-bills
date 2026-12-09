"""Export the aggregates the Power BI model imports. Deterministic text, committed to the repo."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from .engine import Engine
from .meter import fmt_local, fmt_utc, list_stores
from .schema import TABLES
from .setters import trace_setters
from .shave import candidate_results, rank_candidates

Rows = list[list[str]]


def _kwh(value: Decimal) -> str:
    return f"{value:.2f}"


def _kw(value: Decimal) -> str:
    return f"{value:.3f}"


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _dim_store(engine: Engine) -> Rows:
    return [[s.store_id, s.name, s.opened.isoformat()] for s in list_stores(engine.con)]


def _dim_cycle(engine: Engine) -> Rows:
    rows: Rows = []
    for store in engine.stores():
        for number, b in enumerate(engine.bills(store), start=1):
            rows.append(
                [
                    b.cycle_id,
                    b.store,
                    str(number),
                    b.start_date.isoformat(),
                    b.read_date.isoformat(),
                    str(b.days),
                ]
            )
    return rows


def _fact_cycle(engine: Engine) -> Rows:
    return [
        [
            b.cycle_id,
            b.store,
            b.read_date.isoformat(),
            f"{b.hours:.2f}",
            _kwh(b.kwh_on_peak),
            _kwh(b.kwh_off_peak),
            _kwh(b.kwh_total),
            _kw(b.peak_kw),
            _kw(b.summer_on_peak_kw),
            _kw(b.ratchet_kw),
            _kw(b.billed_kw),
            _bool(b.ratchet_binds),
            f"{b.energy_charge:.2f}",
            f"{b.demand_charge:.2f}",
            f"{b.customer_charge:.2f}",
            f"{b.total:.2f}",
            f"{b.ratchet_premium:.2f}",
            f"{b.load_factor:.4f}",
        ]
        for b in engine.all_bills()
    ]


def _fact_setter(engine: Engine) -> Rows:
    tz = engine.tariff.tz
    rows: Rows = []
    for store in engine.stores():
        for s in trace_setters(engine.bills(store)):
            rows.append(
                [
                    s.cycle_id,
                    s.store,
                    s.read_date.isoformat(),
                    s.kind,
                    fmt_local(s.setter_ts, tz),
                    fmt_utc(s.setter_ts),
                    s.setter_cycle_id,
                    _kw(s.setter_kw),
                    _kw(s.billed_kw),
                    f"{s.ratchet_premium:.2f}",
                ]
            )
    return rows


def _fact_shave_value(engine: Engine) -> Rows:
    tz = engine.tariff.tz
    rows: Rows = []
    for store in engine.stores():
        results = candidate_results(engine.series(store), engine.tariff, engine.bills(store))
        rank = {id(r): i for i, r in enumerate(rank_candidates(results), start=1)}
        for r in results:
            rows.append(
                [
                    f"{store}-{fmt_utc(r.interval_ts)}",
                    store,
                    r.cycle_id,
                    fmt_local(r.interval_ts, tz),
                    fmt_utc(r.interval_ts),
                    _kw(r.interval_kw),
                    f"{r.total:.2f}",
                    str(len(r.savings)),
                    str(rank[id(r)]),
                ]
            )
    return rows


_BUILDERS = {
    "DimStore": _dim_store,
    "DimCycle": _dim_cycle,
    "FactCycle": _fact_cycle,
    "FactSetter": _fact_setter,
    "FactShaveValue": _fact_shave_value,
}


def build_tables(engine: Engine) -> dict[str, Rows]:
    return {name: _BUILDERS[name](engine) for name in TABLES}


def write_tables(engine: Engine, out_dir: str | Path) -> list[Path]:
    """Write one CSV per table into `out_dir` and return the paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, rows in build_tables(engine).items():
        path = out / f"{name}.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow([column for column, _ in TABLES[name]])
            writer.writerows(rows)
        paths.append(path)
    return paths
