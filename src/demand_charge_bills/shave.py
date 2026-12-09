"""Counterfactual shave values: re-bill a store with one interval clipped by 1 kW."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

from .billing import UNITS_PER_KW, Bill, CycleStats, bill_cycles
from .meter import StoreSeries
from .tariff import Tariff


@dataclass(frozen=True)
class CycleSaving:
    cycle_id: str
    read_date: dt.date
    billed_before: Decimal
    billed_after: Decimal
    saving: Decimal


@dataclass(frozen=True)
class ShaveResult:
    store: str
    interval_ts: pd.Timestamp
    interval_kw: Decimal
    cycle_id: str  # the cycle the clipped interval belongs to
    clip_kw: int
    savings: list[CycleSaving]

    @property
    def total(self) -> Decimal:
        return sum((s.saving for s in self.savings), Decimal(0))


def shave_interval(
    series: StoreSeries,
    tariff: Tariff,
    idx: int,
    clip_kw: int = 1,
    baseline: list[Bill] | None = None,
    stats: list[CycleStats] | None = None,
) -> ShaveResult:
    """Clip interval `idx` by `clip_kw` kW and report the demand-charge saving per cycle.

    Only the clipped cycle is re-summarised; the ratchet chain is then re-run over every cycle,
    so later cycles whose ratchet came from this interval show their share of the saving.
    """
    if clip_kw <= 0:
        raise ValueError("clip_kw must be positive")
    stats = stats if stats is not None else series.all_stats()
    before = baseline if baseline is not None else bill_cycles(stats, tariff)
    k = series.cycle_index(idx)
    shaved = list(stats)
    shaved[k] = series.cycle_stats(k, clip=(idx, clip_kw * UNITS_PER_KW))
    after = bill_cycles(shaved, tariff)
    savings = [
        CycleSaving(
            cycle_id=b.cycle_id,
            read_date=b.read_date,
            billed_before=b.billed_kw,
            billed_after=a.billed_kw,
            saving=b.demand_charge - a.demand_charge,
        )
        for b, a in zip(before, after, strict=True)
        if b.demand_charge != a.demand_charge
    ]
    return ShaveResult(
        store=series.store,
        interval_ts=series.timestamp(idx),
        interval_kw=Decimal(int(series.kwh_units[idx])) / UNITS_PER_KW,
        cycle_id=stats[k].cycle_id,
        clip_kw=clip_kw,
        savings=savings,
    )


def candidate_results(
    series: StoreSeries, tariff: Tariff, baseline: list[Bill], clip_kw: int = 1
) -> list[ShaveResult]:
    """Shave every cycle's peak interval, the interval that can set a bill."""
    stats = series.all_stats()
    results = []
    for cycle_stats in stats:
        idx = series.index_of(cycle_stats.peak_ts)
        results.append(shave_interval(series, tariff, idx, clip_kw, baseline, stats))
    return results


def rank_candidates(results: list[ShaveResult]) -> list[ShaveResult]:
    """Highest total saving first; ties by store then time so the order is total."""
    return sorted(results, key=lambda r: (-r.total, r.store, r.interval_ts))
