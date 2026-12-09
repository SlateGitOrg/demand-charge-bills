"""Write the PBIP project (TMDL semantic model and PBIR report) from the schema and registry.

Run from the repository root: `python tools/build_pbip.py`. The output under `powerbi/` is
committed; `demand-charge-bills validate-pbi` checks it against the exported CSV files.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from demand_charge_bills.metrics import METRICS
from demand_charge_bills.schema import TABLES, is_kw_column

ROOT = Path(__file__).resolve().parents[1] / "powerbi"
MODEL = ROOT / "StoreEnergy.SemanticModel"
REPORT = ROOT / "StoreEnergy.Report"

SUM_COLUMNS = {
    "kwh_on_peak",
    "kwh_off_peak",
    "kwh_total",
    "energy_charge",
    "demand_charge",
    "customer_charge",
    "total_charge",
    "ratchet_premium",
    "value_usd",
    "kwh",
}
M_TYPES = {
    "string": "type text",
    "int64": "Int64.Type",
    "double": "type number",
    "boolean": "type logical",
}
RELATIONSHIPS = [
    ("DimCycle", "store_id", "DimStore", "store_id"),
    ("FactCycle", "cycle_id", "DimCycle", "cycle_id"),
    ("FactSetter", "cycle_id", "DimCycle", "cycle_id"),
    ("FactShaveValue", "cycle_id", "DimCycle", "cycle_id"),
]
SCHEMA_BASE = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition"


def tag(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "demand-charge-bills/" + "/".join(parts)))


def quote(name: str) -> str:
    return f"'{name}'" if " " in name or "%" in name else name


def m_type(name: str, data_type: str) -> str:
    if data_type == "dateTime":
        return "type datetime" if name.endswith("_utc") else "type date"
    return M_TYPES[data_type]


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def table_tmdl(name: str, columns: list[tuple[str, str]]) -> str:
    lines = [f"table {name}", f"\tlineageTag: {tag(name)}", ""]
    for column, data_type in columns:
        summarize = "sum" if column in SUM_COLUMNS else "none"
        lines += [
            f"\tcolumn {column}",
            f"\t\tdataType: {data_type}",
            f"\t\tlineageTag: {tag(name, column)}",
            f"\t\tsummarizeBy: {summarize}",
            f"\t\tsourceColumn: {column}",
            "",
        ]
        assert not (is_kw_column(column) and summarize != "none")
    for metric in (m for m in METRICS if m.table == name):
        lines += [
            f"\t/// {metric.description}",
            f"\tmeasure {quote(metric.name)} = {metric.dax}",
            f"\t\tformatString: {metric.format_string}",
            f"\t\tlineageTag: {tag(name, metric.name)}",
            "",
        ]
    types = ", ".join(f'{{"{c}", {m_type(c, t)}}}' for c, t in columns)
    lines += [
        f"\tpartition {name} = m",
        "\t\tmode: import",
        "\t\tsource =",
        "\t\t\t\tlet",
        f'\t\t\t\t\tSource = Csv.Document(File.Contents(DataFolder & "{name}.csv"),'
        f' [Delimiter=",", Columns={len(columns)}, Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
        "\t\t\t\t\tHeaders = Table.PromoteHeaders(Source, [PromoteAllScalars=true]),",
        f'\t\t\t\t\tTyped = Table.TransformColumnTypes(Headers, {{{types}}}, "en-US")',
        "\t\t\t\tin",
        "\t\t\t\t\tTyped",
        "",
    ]
    return "\n".join(lines)


def build_model() -> None:
    write(
        MODEL / "definition.pbism", json.dumps({"version": "4.0", "settings": {}}, indent=2) + "\n"
    )
    write(MODEL / "definition" / "database.tmdl", "database\n\tcompatibilityLevel: 1600\n")
    refs = "\n".join(f"ref table {name}" for name in TABLES)
    write(
        MODEL / "definition" / "model.tmdl",
        "model Model\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
        "\tdiscourageImplicitMeasures\n\tsourceQueryCulture: en-US\n\n"
        f"{refs}\nref expression DataFolder\n",
    )
    write(
        MODEL / "definition" / "expressions.tmdl",
        'expression DataFolder = "./data/" meta [IsParameterQuery=true, Type="Text",'
        " IsParameterQueryRequired=true]\n"
        f"\tlineageTag: {tag('DataFolder')}\n",
    )
    rels = []
    for from_table, from_col, to_table, to_col in RELATIONSHIPS:
        rels += [
            f"relationship {tag(from_table, from_col, to_table, to_col)}",
            f"\tfromColumn: {from_table}.{from_col}",
            f"\ttoColumn: {to_table}.{to_col}",
            "",
        ]
    write(MODEL / "definition" / "relationships.tmdl", "\n".join(rels))
    for name, columns in TABLES.items():
        write(MODEL / "definition" / "tables" / f"{name}.tmdl", table_tmdl(name, columns))


def column(table: str, name: str) -> dict:
    return {
        "field": {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}},
        "queryRef": f"{table}.{name}",
        "nativeQueryRef": name,
    }


def measure(name: str) -> dict:
    table = next(m.table for m in METRICS if m.name == name)
    return {
        "field": {"Measure": {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}},
        "queryRef": f"{table}.{name}",
        "nativeQueryRef": name,
    }


def visual(name, kind, x, y, w, h, **roles) -> tuple[str, dict]:
    state = {role: {"projections": items} for role, items in roles.items()}
    return name, {
        "$schema": f"{SCHEMA_BASE}/visualContainer/2.0.0/schema.json",
        "name": name,
        "position": {"x": x, "y": y, "z": 0, "height": h, "width": w},
        "visual": {
            "visualType": kind,
            "query": {"queryState": state},
            "drillFilterOtherVisuals": True,
        },
    }


def store_slicer() -> tuple[str, dict]:
    """A store slicer that opens on one store: cycle charts take Max over whatever is shown."""
    name, spec = visual(
        "store_slicer", "slicer", 20, 20, 220, 110, Values=[column("DimStore", "store_id")]
    )
    spec["filterConfig"] = {
        "filters": [
            {
                "name": "default_store",
                "field": column("DimStore", "store_id")["field"],
                "type": "Categorical",
                "filter": {
                    "Version": 2,
                    "From": [{"Name": "s", "Entity": "DimStore", "Type": 0}],
                    "Where": [
                        {
                            "Condition": {
                                "In": {
                                    "Expressions": [
                                        {
                                            "Column": {
                                                "Expression": {"SourceRef": {"Source": "s"}},
                                                "Property": "store_id",
                                            }
                                        }
                                    ],
                                    "Values": [[{"Literal": {"Value": "'S01'"}}]],
                                }
                            }
                        }
                    ],
                },
            }
        ]
    }
    return name, spec


def pages() -> dict[str, tuple[str, list[tuple[str, dict]]]]:
    cycle_date = column("FactCycle", "read_date")
    cycle_axis = column("DimCycle", "cycle_number")
    return {
        "bill_anatomy": (
            "Bill anatomy",
            [
                store_slicer(),
                visual("card_demand", "card", 260, 20, 230, 110, Values=[measure("Demand Charge")]),
                visual("card_share", "card", 510, 20, 230, 110, Values=[measure("Demand Share %")]),
                visual("card_lf", "card", 760, 20, 230, 110, Values=[measure("Load Factor %")]),
                visual(
                    "card_energy", "card", 1010, 20, 230, 110, Values=[measure("Energy Charge")]
                ),
                visual(
                    "charges_by_cycle",
                    "clusteredColumnChart",
                    20,
                    150,
                    1240,
                    270,
                    Category=[cycle_axis],
                    Y=[measure("Energy Charge"), measure("Demand Charge")],
                ),
                visual(
                    "bill_table",
                    "tableEx",
                    20,
                    440,
                    1240,
                    260,
                    Values=[
                        cycle_date,
                        measure("Energy kWh"),
                        measure("Peak kW"),
                        measure("Billed Demand kW"),
                        measure("Demand Charge"),
                        measure("Load Factor %"),
                    ],
                ),
            ],
        ),
        "ratchet_tail": (
            "Ratchet tail",
            [
                store_slicer(),
                visual(
                    "peak_vs_billed",
                    "lineChart",
                    260,
                    20,
                    1000,
                    330,
                    Category=[cycle_axis],
                    Y=[measure("Peak kW"), measure("Billed Demand kW")],
                ),
                visual(
                    "premium_by_cycle",
                    "clusteredColumnChart",
                    20,
                    370,
                    600,
                    330,
                    Category=[cycle_axis],
                    Y=[measure("Ratchet Premium")],
                ),
                visual(
                    "setter_table",
                    "tableEx",
                    640,
                    370,
                    620,
                    330,
                    Values=[
                        column("FactSetter", "read_date"),
                        column("FactSetter", "setter_kind"),
                        column("FactSetter", "setter_interval_local"),
                        column("FactSetter", "setter_kw"),
                        measure("Setter Premium"),
                    ],
                ),
            ],
        ),
        "shave_targets": (
            "Shave targets",
            [
                store_slicer(),
                visual(
                    "value_by_interval",
                    "barChart",
                    260,
                    20,
                    1000,
                    400,
                    Category=[column("FactShaveValue", "interval_local")],
                    Y=[measure("Shave Value")],
                ),
                visual(
                    "shave_table",
                    "tableEx",
                    20,
                    440,
                    1240,
                    260,
                    Values=[
                        column("FactShaveValue", "rank_in_store"),
                        column("FactShaveValue", "interval_local"),
                        column("FactShaveValue", "interval_kw"),
                        column("FactShaveValue", "cycles_affected"),
                        measure("Shave Value"),
                    ],
                ),
            ],
        ),
    }


def build_report() -> None:
    definition = REPORT / "definition"
    write(
        REPORT / "definition.pbir",
        json.dumps(
            {
                "version": "4.0",
                "datasetReference": {"byPath": {"path": "../StoreEnergy.SemanticModel"}},
            },
            indent=2,
        )
        + "\n",
    )
    write(
        definition / "version.json",
        json.dumps(
            {"$schema": f"{SCHEMA_BASE}/versionMetadata/1.0.0/schema.json", "version": "2.0.0"},
            indent=2,
        )
        + "\n",
    )
    write(
        definition / "report.json",
        json.dumps(
            {
                "$schema": f"{SCHEMA_BASE}/report/2.0.0/schema.json",
                "themeCollection": {
                    "baseTheme": {
                        "name": "CY24SU10",
                        "reportVersionAtImport": "5.61",
                        "type": "SharedResources",
                    }
                },
                "layoutOptimization": "None",
            },
            indent=2,
        )
        + "\n",
    )
    layout = pages()
    write(
        definition / "pages" / "pages.json",
        json.dumps(
            {
                "$schema": f"{SCHEMA_BASE}/pagesMetadata/1.0.0/schema.json",
                "pageOrder": list(layout),
                "activePageName": next(iter(layout)),
            },
            indent=2,
        )
        + "\n",
    )
    for page_id, (title, visuals) in layout.items():
        write(
            definition / "pages" / page_id / "page.json",
            json.dumps(
                {
                    "$schema": f"{SCHEMA_BASE}/page/2.0.0/schema.json",
                    "name": page_id,
                    "displayName": title,
                    "displayOption": "FitToPage",
                    "height": 720,
                    "width": 1280,
                },
                indent=2,
            )
            + "\n",
        )
        for visual_id, spec in visuals:
            write(
                definition / "pages" / page_id / "visuals" / visual_id / "visual.json",
                json.dumps(spec, indent=2) + "\n",
            )


def main() -> None:
    write(
        ROOT / "StoreEnergy.pbip",
        json.dumps(
            {
                "version": "1.0",
                "artifacts": [{"report": {"path": "StoreEnergy.Report"}}],
                "settings": {"enableAutoRecovery": True},
            },
            indent=2,
        )
        + "\n",
    )
    build_model()
    build_report()


if __name__ == "__main__":
    main()
