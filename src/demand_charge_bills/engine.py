"""The billing engine: DuckDB meter data plus a tariff in, cycle bills out."""

from __future__ import annotations

from pathlib import Path

import duckdb

from .billing import Bill, CycleStats, bill_cycles
from .meter import StoreSeries, list_stores, load_series, open_database
from .tariff import Tariff


class Engine:
    def __init__(self, con: duckdb.DuckDBPyConnection, tariff: Tariff) -> None:
        self.con = con
        self.tariff = tariff
        self._series: dict[str, StoreSeries] = {}
        self._stats: dict[str, list[CycleStats]] = {}
        self._bills: dict[str, list[Bill]] = {}

    @classmethod
    def open(cls, db_path: str | Path, tariff: Tariff) -> Engine:
        return cls(open_database(db_path), tariff)

    def close(self) -> None:
        self.con.close()

    def stores(self) -> list[str]:
        return [s.store_id for s in list_stores(self.con)]

    def series(self, store: str) -> StoreSeries:
        if store not in self._series:
            if store not in self.stores():
                raise KeyError(f"unknown store {store}")
            self._series[store] = load_series(self.con, store, self.tariff)
        return self._series[store]

    def stats(self, store: str) -> list[CycleStats]:
        if store not in self._stats:
            self._stats[store] = self.series(store).all_stats()
        return self._stats[store]

    def bills(self, store: str) -> list[Bill]:
        if store not in self._bills:
            self._bills[store] = bill_cycles(self.stats(store), self.tariff)
        return self._bills[store]

    def all_bills(self) -> list[Bill]:
        return [bill for store in self.stores() for bill in self.bills(store)]
