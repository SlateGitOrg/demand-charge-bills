from __future__ import annotations

import shutil

import pytest
from typer.testing import CliRunner

from demand_charge_bills.cli import app

from .conftest import squash

runner = CliRunner()


@pytest.fixture(scope="module")
def args(db_path, repo_root):
    return ["--db", str(db_path), "--tariff", str(repo_root / "tariff.yaml")]


def run(*argv: str):
    result = runner.invoke(app, list(argv))
    return result.exit_code, squash(result.output)


def test_bill_prints_the_cycle_table(args):
    code, out = run("bill", "--store", "S03", "--since", "2024-06-01", "--limit", "5", *args)
    assert code == 0
    assert "Store S03: 5 cycles" in out
    assert "read date kWh peak kW ratchet kW billed kW setter premium $ total $" in out
    assert "2024-08-09" in out and "2024-07-16 15:45" in out


def test_setters_lists_the_ratchet_premium(args):
    code, out = run("setters", "--store", "S03", "--since", "2024-08-01", "--limit", "12", *args)
    assert code == 0
    assert "ratchet" in out and "S03" in out
    assert "Ratchet premium in these cycles: $" in out


def test_shave_interval_reports_each_cycle_and_the_total(args):
    code, out = run("shave", "--store", "S03", "--interval", "2024-07-16 15:45", *args)
    assert code == 0
    assert "clip 1 kW from 2024-07-16 15:45-05:00" in out
    assert "Total saving: $147.00" in out  # 15 + 11 x 12


def test_shave_interval_accepts_a_utc_offset_timestamp(args):
    code, out = run("shave", "--store", "S03", "--interval", "2024-07-16T20:45:00Z", *args)
    assert code == 0 and "Total saving: $147.00" in out


def test_shave_of_a_non_setter_reports_no_change(args):
    code, out = run("shave", "--store", "S03", "--interval", "2024-07-16 03:00", *args)
    assert code == 0
    assert "No bill changes" in out and "Total saving: $0.00" in out


def test_shave_top_ranks_the_spike_first(args):
    code, out = run("shave", "--store", "S03", "--top", "5", *args)
    assert code == 0
    assert "Top 5 intervals to shave by 1 kW" in out
    assert "1 S03 2024-07-16 15:45-05:00 369.0 12 147.00" in out


def test_shave_top_without_a_store_ranks_across_stores(args):
    code, out = run("shave", "--top", "3", *args)
    assert code == 0 and "Top 3 intervals" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["shave"],
        ["shave", "--top", "3", "--interval", "2024-07-16 15:45"],
        ["shave", "--interval", "2024-07-16 15:45"],
        ["shave", "--store", "S03", "--interval", "2024-07-16 15:50"],
        ["shave", "--store", "S99", "--top", "3"],
        ["bill", "--store", "S99"],
        ["shave", "--store", "S03", "--interval", "garbage"],
    ],
)
def test_bad_arguments_exit_with_an_error(args, argv):
    code, out = run(*argv, *args)
    assert code == 2
    assert out.startswith("error:") or "error:" in out


def test_ambiguous_local_time_asks_for_an_offset(args):
    code, out = run("shave", "--store", "S03", "--interval", "2024-11-03 01:15", *args)
    assert code == 2 and "UTC offset" in out


def test_nonexistent_local_time_asks_for_an_offset(args):
    code, out = run("shave", "--store", "S03", "--interval", "2024-03-10 02:15", *args)
    assert code == 2 and "UTC offset" in out


def test_missing_database_is_a_clean_error(repo_root, tmp_path):
    code, out = run(
        "bill",
        "--store",
        "S03",
        "--db",
        str(tmp_path / "none.duckdb"),
        "--tariff",
        str(repo_root / "tariff.yaml"),
    )
    assert code == 2 and "run `demand-charge-bills generate`" in out


def test_reconcile_exits_1_and_names_the_determinant(args, repo_root):
    code, out = run("reconcile", *args, "--bills-dir", str(repo_root / "data" / "bills"))
    assert code == 1
    assert "Compared 268 utility bills with 268 engine bills." in out
    assert "S07 read 2024-09-12" in out
    assert "differing determinant: billed_demand_kw" in out
    assert out.count("read 20") == 1


def test_export_and_validate_round_trip(args, repo_root, tmp_path):
    project = tmp_path / "powerbi"
    shutil.copytree(repo_root / "powerbi", project)
    code, out = run("export-pbi", *args, "--out", str(project / "data"))
    assert code == 0 and "FactCycle.csv" in out
    code, out = run("validate-pbi", "--project", str(project))
    assert code == 0
    assert "tables 5" in out and "measures 10 (names and DAX match the registry)" in out
    assert out.endswith("OK")


def test_validate_pbi_exits_1_on_a_broken_project(repo_root, tmp_path):
    project = tmp_path / "powerbi"
    shutil.copytree(repo_root / "powerbi", project)
    (project / "data" / "FactCycle.csv").unlink()
    code, out = run("validate-pbi", "--project", str(project))
    assert code == 1 and "FactCycle.csv is missing" in out


def test_generate_writes_the_database_and_fixtures(repo_root, tmp_path):
    db = tmp_path / "m.duckdb"
    bills = tmp_path / "bills"
    result = runner.invoke(
        app,
        [
            "generate",
            "--db",
            str(db),
            "--bills-dir",
            str(bills),
            "--tariff",
            str(repo_root / "tariff.yaml"),
        ],
    )
    code = result.exit_code
    assert code == 0
    assert db.exists()
    committed = sorted(p.name for p in (repo_root / "data" / "bills").glob("*.csv"))
    assert sorted(p.name for p in bills.glob("*.csv")) == committed
    for name in committed:
        assert (bills / name).read_text() == (repo_root / "data" / "bills" / name).read_text()


def test_version_and_help():
    code, out = run("version")
    assert code == 0 and out == "0.1.0"
    code, out = run("--help")
    assert code == 0
    for command in (
        "generate",
        "bill",
        "setters",
        "shave",
        "reconcile",
        "export-pbi",
        "validate-pbi",
    ):
        assert command in out
