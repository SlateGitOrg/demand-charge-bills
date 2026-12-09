"""Column layout of the CSV files the Power BI model reads. One source for export and checks."""

from __future__ import annotations

TABLES: dict[str, list[tuple[str, str]]] = {
    "DimStore": [
        ("store_id", "string"),
        ("store_name", "string"),
        ("opened_date", "dateTime"),
    ],
    "DimCycle": [
        ("cycle_id", "string"),
        ("store_id", "string"),
        ("cycle_number", "int64"),
        ("cycle_start", "dateTime"),
        ("read_date", "dateTime"),
        ("days", "int64"),
    ],
    "FactCycle": [
        ("cycle_id", "string"),
        ("store_id", "string"),
        ("read_date", "dateTime"),
        ("hours", "double"),
        ("kwh_on_peak", "double"),
        ("kwh_off_peak", "double"),
        ("kwh_total", "double"),
        ("peak_kw", "double"),
        ("summer_on_peak_kw", "double"),
        ("ratchet_kw", "double"),
        ("billed_kw", "double"),
        ("ratchet_binds", "boolean"),
        ("energy_charge", "double"),
        ("demand_charge", "double"),
        ("customer_charge", "double"),
        ("total_charge", "double"),
        ("ratchet_premium", "double"),
        ("load_factor", "double"),
    ],
    "FactSetter": [
        ("cycle_id", "string"),
        ("store_id", "string"),
        ("read_date", "dateTime"),
        ("setter_kind", "string"),
        ("setter_interval_local", "string"),
        ("setter_interval_utc", "dateTime"),
        ("setter_cycle_id", "string"),
        ("setter_kw", "double"),
        ("billed_kw", "double"),
        ("ratchet_premium", "double"),
    ],
    "FactShaveValue": [
        ("candidate_id", "string"),
        ("store_id", "string"),
        ("cycle_id", "string"),
        ("interval_local", "string"),
        ("interval_utc", "dateTime"),
        ("interval_kw", "double"),
        ("value_usd", "double"),
        ("cycles_affected", "int64"),
        ("rank_in_store", "int64"),
    ],
}


def is_kw_column(name: str) -> bool:
    """Demand columns are named *_kw. They are never summed: a sum of peaks is not a peak."""
    return name.endswith("_kw")
