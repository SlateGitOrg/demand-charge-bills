"""The measure registry: the names, DAX and Python reference for every measure in the model.

The semantic model's measures must match this registry exactly (`validate-pbi` enforces it),
so the tested Python definition and the DAX shipped in the PBIP cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Metric:
    name: str
    table: str  # table that holds the measure
    dax: str
    format_string: str
    reference: Callable[[dict[str, pd.DataFrame]], float]
    description: str


def _sum(column: str) -> Callable[[dict[str, pd.DataFrame]], float]:
    return lambda frames: float(frames["FactCycle"][column].sum())


def _load_factor(frames: dict[str, pd.DataFrame]) -> float:
    cycles = frames["FactCycle"]
    hours = float(cycles["hours"].sum())
    return float((cycles["load_factor"] * cycles["hours"]).sum() / hours) if hours else 0.0


def _demand_share(frames: dict[str, pd.DataFrame]) -> float:
    cycles = frames["FactCycle"]
    total = float(cycles["total_charge"].sum())
    return float(cycles["demand_charge"].sum() / total) if total else 0.0


METRICS: list[Metric] = [
    Metric(
        "Energy kWh",
        "FactCycle",
        "SUM(FactCycle[kwh_total])",
        "#,0",
        _sum("kwh_total"),
        "Billed energy in kWh.",
    ),
    Metric(
        "Energy Charge",
        "FactCycle",
        "SUM(FactCycle[energy_charge])",
        "$#,0.00",
        _sum("energy_charge"),
        "Time-of-use energy charges in dollars.",
    ),
    Metric(
        "Demand Charge",
        "FactCycle",
        "SUM(FactCycle[demand_charge])",
        "$#,0.00",
        _sum("demand_charge"),
        "Billed demand kW times the demand rate, in dollars.",
    ),
    Metric(
        "Ratchet Premium",
        "FactCycle",
        "SUM(FactCycle[ratchet_premium])",
        "$#,0.00",
        _sum("ratchet_premium"),
        "Dollars paid for demand above the cycle's actual peak because of the ratchet.",
    ),
    Metric(
        "Setter Premium",
        "FactSetter",
        "SUM(FactSetter[ratchet_premium])",
        "$#,0.00",
        lambda frames: float(frames["FactSetter"]["ratchet_premium"].sum()),
        "Ratchet premium of the bills a setter row describes. Unlike Ratchet Premium it is"
        " measured on FactSetter, so a setter table shows each bill's own premium.",
    ),
    Metric(
        "Billed Demand kW",
        "FactCycle",
        "MAXX(FactCycle, FactCycle[billed_kw])",
        "#,0.0",
        lambda frames: float(frames["FactCycle"]["billed_kw"].max()),
        "Highest billed demand among the selected cycles. Demand is never summed.",
    ),
    Metric(
        "Peak kW",
        "FactCycle",
        "MAX(FactCycle[peak_kw])",
        "#,0.0",
        lambda frames: float(frames["FactCycle"]["peak_kw"].max()),
        "Highest actual 15-minute demand among the selected cycles.",
    ),
    Metric(
        "Load Factor %",
        "FactCycle",
        "DIVIDE(SUMX(FactCycle, FactCycle[load_factor] * FactCycle[hours]), SUM(FactCycle[hours]))",
        "0.0%",
        _load_factor,
        "Average kW over peak kW, weighted by cycle hours.",
    ),
    Metric(
        "Demand Share %",
        "FactCycle",
        "DIVIDE([Demand Charge], SUM(FactCycle[total_charge]))",
        "0.0%",
        _demand_share,
        "Demand charges as a share of the total bill.",
    ),
    Metric(
        "Shave Value",
        "FactShaveValue",
        "SUM(FactShaveValue[value_usd])",
        "$#,0.00",
        lambda frames: float(frames["FactShaveValue"]["value_usd"].sum()),
        "Dollars saved across all affected bills by shaving 1 kW from the candidate interval. "
        "Each row is a separate what-if; rows that share a ratchet chain overlap, so a total over "
        "several rows is not an achievable saving.",
    ),
]

METRIC_NAMES = [m.name for m in METRICS]


def by_name(name: str) -> Metric:
    for metric in METRICS:
        if metric.name == name:
            return metric
    raise KeyError(name)
