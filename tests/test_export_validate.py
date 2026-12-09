from __future__ import annotations

import csv
import json
import shutil

import pandas as pd
import pytest

from demand_charge_bills.export import build_tables, write_tables
from demand_charge_bills.metrics import METRIC_NAMES, METRICS, by_name
from demand_charge_bills.schema import TABLES, is_kw_column
from demand_charge_bills.validate import (
    enclosing_function,
    filter_reach,
    load_model,
    parse_relationships,
    parse_table,
    validate_project,
)


@pytest.fixture(scope="module")
def fresh_export(engine, tmp_path_factory):
    out = tmp_path_factory.mktemp("export")
    write_tables(engine, out)
    return out


@pytest.fixture()
def project(repo_root, tmp_path):
    """A scratch copy of the committed PBIP project and data."""
    target = tmp_path / "powerbi"
    shutil.copytree(repo_root / "powerbi", target)
    return target


def test_committed_csvs_equal_a_fresh_export(repo_root, fresh_export):
    names = sorted(p.name for p in (repo_root / "powerbi" / "data").glob("*.csv"))
    assert names == sorted(f"{t}.csv" for t in TABLES)
    for name in names:
        committed = (repo_root / "powerbi" / "data" / name).read_bytes()
        assert committed == (fresh_export / name).read_bytes(), name


def test_export_schema_and_row_counts(engine):
    tables = build_tables(engine)
    assert set(tables) == set(TABLES)
    for name, rows in tables.items():
        assert rows, name
        assert all(len(r) == len(TABLES[name]) for r in rows), name
    assert len(tables["FactCycle"]) == len(tables["DimCycle"]) == len(tables["FactSetter"])
    assert len(tables["FactShaveValue"]) == len(tables["FactCycle"])


def test_cycle_export_matches_the_engine(engine, repo_root):
    frame = pd.read_csv(repo_root / "powerbi" / "data" / "FactCycle.csv")
    s03 = frame[frame["store_id"] == "S03"]
    bills = engine.bills("S03")
    assert list(s03["billed_kw"]) == [float(b.billed_kw) for b in bills]
    assert s03["ratchet_premium"].sum() == pytest.approx(
        float(sum(b.ratchet_premium for b in bills))
    )


def test_validate_passes_on_the_committed_project(repo_root):
    result = validate_project(repo_root / "powerbi")
    assert result.errors == []
    assert len(result.summary) == 6


def test_metric_registry_matches_the_model_and_reference_values(repo_root):
    assert len(METRIC_NAMES) == len(set(METRIC_NAMES)) == 10
    frames = {
        "FactCycle": pd.read_csv(repo_root / "powerbi" / "data" / "FactCycle.csv"),
        "FactShaveValue": pd.read_csv(repo_root / "powerbi" / "data" / "FactShaveValue.csv"),
        "FactSetter": pd.read_csv(repo_root / "powerbi" / "data" / "FactSetter.csv"),
    }
    # Setter Premium is the same dollars as Ratchet Premium, measured on the setter rows.
    assert by_name("Setter Premium").reference(frames) == pytest.approx(
        by_name("Ratchet Premium").reference(frames)
    )
    cycles = frames["FactCycle"]
    assert by_name("Peak kW").reference(frames) == cycles["peak_kw"].max()
    assert by_name("Billed Demand kW").reference(frames) == cycles["billed_kw"].max()
    assert by_name("Energy kWh").reference(frames) == pytest.approx(cycles["kwh_total"].sum())
    share = by_name("Demand Share %").reference(frames)
    assert share == pytest.approx(cycles["demand_charge"].sum() / cycles["total_charge"].sum())
    assert 0.2 < share < 0.4  # about a third of the bill, as the problem statement says
    s03 = {"FactCycle": cycles[cycles["store_id"] == "S03"]}
    lf = by_name("Load Factor %").reference(s03)
    assert 0.4 < lf < 0.8
    single = {"FactCycle": s03["FactCycle"].iloc[[4]]}
    assert by_name("Load Factor %").reference(single) == pytest.approx(
        single["FactCycle"]["load_factor"].iloc[0]
    )


def test_peak_is_a_max_not_a_sum_in_every_kw_measure():
    for metric in METRICS:
        for token in ("SUM(", "AVERAGE(", "SUMX("):
            if token in metric.dax:
                inner = metric.dax.split(token, 1)[1]
                assert not any(is_kw_column(col) for col in _columns_in(inner)), metric.name


def _columns_in(text: str) -> list[str]:
    import re

    return re.findall(r"\[([a-z_]+)\]", text)


def test_summing_peak_kw_fails_the_lint(project):
    path = project / "StoreEnergy.SemanticModel" / "definition" / "tables" / "FactCycle.tmdl"
    text = path.read_text()
    assert "MAX(FactCycle[peak_kw])" in text
    path.write_text(text.replace("MAX(FactCycle[peak_kw])", "SUM(FactCycle[peak_kw])"))
    result = validate_project(project)
    assert any("aggregates kW column" in e and "Peak kW" in e for e in result.errors)
    assert any("differs from the registry" in e for e in result.errors)


def test_a_kw_column_that_summarizes_fails_the_lint(project):
    path = project / "StoreEnergy.SemanticModel" / "definition" / "tables" / "FactCycle.tmdl"
    lines = path.read_text().splitlines()
    at = lines.index("\tcolumn billed_kw")
    assert lines[at + 3] == "\t\tsummarizeBy: none"
    lines[at + 3] = "\t\tsummarizeBy: sum"
    path.write_text("\n".join(lines) + "\n")
    result = validate_project(project)
    assert any("summarizeBy: none" in e and "billed_kw" in e for e in result.errors)


def test_a_missing_csv_column_fails(project):
    path = project / "data" / "FactCycle.csv"
    text = path.read_text()
    path.write_text(text.replace("peak_kw,", "peak,", 1))
    result = validate_project(project)
    assert any(
        "FactCycle.csv: header does not match" in e and "peak_kw" in e for e in result.errors
    )


def test_a_missing_model_column_fails(project):
    path = project / "StoreEnergy.SemanticModel" / "definition" / "tables" / "FactCycle.tmdl"
    lines = path.read_text().splitlines()
    at = lines.index("\tcolumn peak_kw")
    del lines[at : at + 6]
    path.write_text("\n".join(lines) + "\n")
    result = validate_project(project)
    assert any("missing column FactCycle[peak_kw]" in e for e in result.errors)
    assert any("header does not match" in e for e in result.errors)


def test_an_unregistered_measure_fails(project):
    path = project / "StoreEnergy.SemanticModel" / "definition" / "tables" / "FactCycle.tmdl"
    text = path.read_text()
    path.write_text(
        text.replace(
            "\tpartition FactCycle",
            "\tmeasure 'Rogue' = COUNTROWS(FactCycle)\n\n\tpartition FactCycle",
        )
    )
    result = validate_project(project)
    assert any("'Rogue' is not in the registry" in e for e in result.errors)


def test_a_registered_measure_missing_from_the_model_fails(project):
    path = project / "StoreEnergy.SemanticModel" / "definition" / "tables" / "FactShaveValue.tmdl"
    text = path.read_text()
    path.write_text(text.replace("\tmeasure 'Shave Value'", "\tmeasure 'Shave Dollars'"))
    result = validate_project(project)
    assert any("registered measure 'Shave Value' is missing" in e for e in result.errors)


def test_a_wrong_csv_value_type_fails(project):
    path = project / "data" / "FactCycle.csv"
    with path.open(newline="") as handle:
        rows = list(csv.reader(handle))
    rows[3][rows[0].index("billed_kw")] = "n/a"
    with path.open("w", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    result = validate_project(project)
    assert any("billed_kw='n/a' is not double" in e for e in result.errors)


def test_a_broken_relationship_key_fails(project):
    path = project / "data" / "DimCycle.csv"
    path.write_text(path.read_text().replace("S01-2023", "S01-2099", 1))
    result = validate_project(project)
    assert any("have no match" in e for e in result.errors)


def test_a_report_binding_to_a_missing_field_fails(project):
    visual = (
        project
        / "StoreEnergy.Report"
        / "definition"
        / "pages"
        / "bill_anatomy"
        / "visuals"
        / "bill_table"
        / "visual.json"
    )
    text = visual.read_text()
    visual.write_text(text.replace('"Property": "Peak kW"', '"Property": "Peak Kilowatts"'))
    result = validate_project(project)
    assert any("binds missing measure Peak Kilowatts" in e for e in result.errors)


def test_a_report_that_sums_a_kw_column_fails(project):
    visual = (
        project
        / "StoreEnergy.Report"
        / "definition"
        / "pages"
        / "ratchet_tail"
        / "visuals"
        / "setter_table"
        / "visual.json"
    )
    spec = json.loads(visual.read_text())
    column = spec["visual"]["query"]["queryState"]["Values"]["projections"][3]["field"]
    spec["visual"]["query"]["queryState"]["Values"]["projections"][3]["field"] = {
        "Aggregation": {"Expression": column, "Function": 0}
    }
    visual.write_text(json.dumps(spec))
    result = validate_project(project)
    assert any("aggregates kW column FactSetter[setter_kw]" in e for e in result.errors)


def _setter_projection(project, index, field=None):
    visual = (
        project
        / "StoreEnergy.Report"
        / "definition"
        / "pages"
        / "ratchet_tail"
        / "visuals"
        / "setter_table"
        / "visual.json"
    )
    spec = json.loads(visual.read_text())
    projections = spec["visual"]["query"]["queryState"]["Values"]["projections"]
    if field is not None:
        projections[index]["field"] = field
        visual.write_text(json.dumps(spec))
    return projections[index]["field"]


def test_a_report_that_takes_max_of_a_kw_column_passes(project):
    column = _setter_projection(project, 3)
    _setter_projection(project, 3, {"Aggregation": {"Expression": column, "Function": 4}})
    assert validate_project(project).errors == []


@pytest.mark.parametrize(("function", "name"), [(2, "distinct count"), (3, "min"), (5, "count")])
def test_other_aggregations_of_a_kw_column_fail(project, function, name):
    column = _setter_projection(project, 3)
    _setter_projection(project, 3, {"Aggregation": {"Expression": column, "Function": function}})
    errors = validate_project(project).errors
    assert any("aggregates kW column FactSetter[setter_kw]" in e for e in errors), name


def test_a_fact_row_next_to_a_measure_it_does_not_filter_fails(project):
    # FactSetter is on the many side, so its rows cannot filter FactCycle's measure.
    measure = {
        "Measure": {
            "Expression": {"SourceRef": {"Entity": "FactCycle"}},
            "Property": "Ratchet Premium",
        }
    }
    _setter_projection(project, 4, measure)
    errors = validate_project(project).errors
    assert any(
        "FactSetter columns next to measure 'Ratchet Premium'" in e and "same total" in e
        for e in errors
    )


def test_a_dimension_filters_the_facts_but_a_fact_filters_nothing_else(repo_root):
    reach = filter_reach(load_model(repo_root / "powerbi" / "StoreEnergy.SemanticModel"))
    assert {"FactCycle", "FactSetter", "FactShaveValue"} <= reach["DimStore"]
    assert "FactCycle" not in reach["FactSetter"]


def test_a_missing_data_file_fails(project):
    (project / "data" / "DimStore.csv").unlink()
    assert any("DimStore.csv is missing" in e for e in validate_project(project).errors)


def test_a_missing_project_file_fails(tmp_path):
    result = validate_project(tmp_path)
    assert result.errors and "StoreEnergy.pbip is missing" in result.errors[0]


@pytest.mark.parametrize(
    ("expression", "needle", "expected"),
    [
        ("MAX(T[a_kw])", "T[a_kw]", "MAX"),
        ("MAXX(T, T[a_kw])", "T[a_kw]", "MAXX"),
        ("SUM(T[a_kw])", "T[a_kw]", "SUM"),
        ("MAX(FILTER(T, T[a_kw] > 1))", "T[a_kw]", "FILTER"),
        ("DIVIDE(MAX(T[a_kw]), 2)", "T[a_kw]", "MAX"),
        ("T[a_kw]", "T[a_kw]", None),
    ],
)
def test_enclosing_function(expression, needle, expected):
    assert enclosing_function(expression, expression.index(needle)) == expected


def test_tmdl_parsers_handle_a_small_model():
    table = parse_table(
        "table T\n\tcolumn a\n\t\tdataType: string\n\t\tsummarizeBy: none\n\t\tsourceColumn: a\n\n"
        "\tmeasure 'M x' = SUM(T[b])\n\t\tformatString: 0\n\n"
        '\tpartition T = m\n\t\tsource =\n\t\t\t\tFile.Contents(DataFolder & "T.csv")\n'
    )
    assert table.name == "T"
    assert [(c.name, c.data_type) for c in table.columns] == [("a", "string")]
    assert [(m.name, m.expression) for m in table.measures] == [("M x", "SUM(T[b])")]
    assert table.csv_files == ["T.csv"]
    rels = parse_relationships("relationship r1\n\tfromColumn: A.x\n\ttoColumn: B.y\n")
    assert (rels[0].from_column, rels[0].to_column) == ("A.x", "B.y")
