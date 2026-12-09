"""Command line: generate, bill, setters, shave, reconcile, export-pbi, validate-pbi."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import pandas as pd
import typer

from . import __version__
from .billing import Bill
from .engine import Engine
from .export import write_tables
from .fixtures import write_fixtures
from .generator import SEED, generate
from .meter import fmt_local, write_database
from .reconcile import load_utility_bills, reconcile
from .render import format_table
from .setters import trace_setters
from .shave import candidate_results, rank_candidates, shave_interval
from .tariff import Tariff, TariffError, load_tariff
from .validate import validate_project

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Demand charges with a ratchet: bill, trace setters, price a shaved kW.",
)

DbOption = Annotated[Path, typer.Option("--db", help="DuckDB file made by `generate`.")]
TariffOption = Annotated[Path, typer.Option("--tariff", help="Tariff YAML file.")]
DEFAULT_DB = Path("data/demand-charge-bills.duckdb")
DEFAULT_TARIFF = Path("tariff.yaml")
DEFAULT_BILLS = Path("data/bills")


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(2)


def _engine(db: Path, tariff_path: Path) -> Engine:
    try:
        return Engine.open(db, load_tariff(tariff_path))
    except (TariffError, FileNotFoundError) as exc:
        raise _fail(str(exc)) from exc


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _kw(value: Decimal) -> str:
    return f"{value:,.1f}"


def _window(bills: list[Bill], since: dt.datetime | None, limit: int | None) -> list[Bill]:
    if since is not None:
        bills = [b for b in bills if b.read_date >= since.date()]
    return bills[:limit] if limit is not None else bills


def _parse_interval(text: str, tariff: Tariff) -> pd.Timestamp:
    """A timestamp with an offset is absolute; one without is local interval-start time."""
    try:
        stamp = pd.Timestamp(text)
    except ValueError as exc:
        raise _fail(f"cannot read timestamp {text!r}") from exc
    if stamp.tzinfo is None:
        try:
            stamp = stamp.tz_localize(tariff.tz, ambiguous="raise", nonexistent="raise")
        except ValueError as exc:  # pandas raises ValueError for both cases
            raise _fail(f"{text!r} is not a unique local time; give a UTC offset") from exc
    return stamp.tz_convert("UTC")


@app.callback()
def _main() -> None:
    pass


@app.command("version")
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@app.command("generate")
def generate_cmd(
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    bills_dir: Annotated[
        Path, typer.Option(help="Where utility bill fixtures go.")
    ] = DEFAULT_BILLS,
    seed: Annotated[int, typer.Option(help="Generator seed.")] = SEED,
) -> None:
    """Generate eight stores of 15-minute meter data and the utility bill fixtures."""
    try:
        parsed = load_tariff(tariff)
    except TariffError as exc:
        raise _fail(str(exc)) from exc
    data = generate(seed)
    write_database(db, data)
    typer.echo(f"{len(data.intervals):,} intervals for {len(data.stores)} stores -> {db}")
    engine = Engine.open(db, parsed)
    try:
        paths = write_fixtures(bills_dir, engine.all_bills(), parsed)
    finally:
        engine.close()
    typer.echo(f"{len(paths)} utility bill files -> {bills_dir}")


@app.command()
def bill(
    store: Annotated[str, typer.Option(help="Store id, e.g. S03.")],
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    since: Annotated[dt.datetime | None, typer.Option(help="First read date to show.")] = None,
    limit: Annotated[int | None, typer.Option(help="Most cycles to show.")] = None,
) -> None:
    """Bill every cycle of a store."""
    engine = _engine(db, tariff)
    try:
        bills = _window(engine.bills(store), since, limit)
        tz = engine.tariff.tz
    except KeyError as exc:
        raise _fail(str(exc.args[0])) from exc
    finally:
        engine.close()
    rows = [
        [
            b.read_date.isoformat(),
            f"{b.kwh_total:,.0f}",
            _kw(b.peak_kw),
            _kw(b.ratchet_kw),
            _kw(b.billed_kw),
            fmt_local(b.setter_ts, tz)[:16],
            _money(b.ratchet_premium),
            _money(b.total),
        ]
        for b in bills
    ]
    headers = [
        "read date",
        "kWh",
        "peak kW",
        "ratchet kW",
        "billed kW",
        "setter",
        "premium $",
        "total $",
    ]
    typer.echo(f"Store {store}: {len(bills)} cycles")
    typer.echo(format_table(headers, rows, left=(5,)))


@app.command()
def setters(
    store: Annotated[str, typer.Option(help="Store id, e.g. S03.")],
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    since: Annotated[dt.datetime | None, typer.Option(help="First read date to show.")] = None,
    limit: Annotated[int | None, typer.Option(help="Most cycles to show.")] = None,
) -> None:
    """Show the interval that set each bill's demand and the ratchet premium."""
    engine = _engine(db, tariff)
    try:
        bills = _window(engine.bills(store), since, limit)
        tz = engine.tariff.tz
    except KeyError as exc:
        raise _fail(str(exc.args[0])) from exc
    finally:
        engine.close()
    traced = trace_setters(bills)
    rows = [
        [
            s.read_date.isoformat(),
            s.kind,
            fmt_local(s.setter_ts, tz),
            s.setter_cycle_id.split("-", 1)[1],
            _kw(s.setter_kw),
            _kw(s.billed_kw),
            _money(s.ratchet_premium),
        ]
        for s in traced
    ]
    headers = [
        "read date",
        "kind",
        "setter interval",
        "set in cycle",
        "setter kW",
        "billed kW",
        "premium $",
    ]
    typer.echo(f"Store {store}: setter of each bill")
    typer.echo(format_table(headers, rows, left=(1, 2, 3)))
    premium = sum((s.ratchet_premium for s in traced), Decimal(0))
    typer.echo(f"Ratchet premium in these cycles: ${_money(premium)}")


@app.command()
def shave(
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    store: Annotated[
        str | None, typer.Option(help="Store id; all stores for --top if omitted.")
    ] = None,
    interval: Annotated[
        str | None, typer.Option(help="Interval start; local time or with offset.")
    ] = None,
    top: Annotated[
        int | None, typer.Option(help="Rank each cycle's peak interval; show N.")
    ] = None,
    clip_kw: Annotated[int, typer.Option(help="kW to clip.")] = 1,
) -> None:
    """Price shaving kW from one interval, or rank the intervals most worth shaving."""
    if (interval is None) == (top is None):
        raise _fail("give exactly one of --interval or --top")
    engine = _engine(db, tariff)
    try:
        tz = engine.tariff.tz
        if interval is not None:
            if store is None:
                raise _fail("--interval needs --store")
            series = engine.series(store)
            idx = series.index_of(_parse_interval(interval, engine.tariff))
            result = shave_interval(series, engine.tariff, idx, clip_kw, engine.bills(store))
            typer.echo(
                f"Store {store}: clip {clip_kw} kW from {fmt_local(result.interval_ts, tz)}"
                f" ({_kw(result.interval_kw)} kW, cycle {result.cycle_id})"
            )
            if not result.savings:
                typer.echo("No bill changes: this interval does not set any billed demand.")
            else:
                rows = [
                    [
                        s.read_date.isoformat(),
                        _kw(s.billed_before),
                        _kw(s.billed_after),
                        _money(s.saving),
                    ]
                    for s in result.savings
                ]
                typer.echo(format_table(["read date", "billed kW", "after kW", "saving $"], rows))
            typer.echo(f"Total saving: ${_money(result.total)}")
        else:
            assert top is not None
            stores = [store] if store else engine.stores()
            ranked = rank_candidates(
                [
                    r
                    for s in stores
                    for r in candidate_results(
                        engine.series(s), engine.tariff, engine.bills(s), clip_kw
                    )
                ]
            )[:top]
            rows = [
                [
                    str(i),
                    r.store,
                    fmt_local(r.interval_ts, tz),
                    _kw(r.interval_kw),
                    str(len(r.savings)),
                    _money(r.total),
                ]
                for i, r in enumerate(ranked, start=1)
            ]
            typer.echo(f"Top {len(rows)} intervals to shave by {clip_kw} kW")
            headers = ["#", "store", "interval", "kW", "bills", "value $"]
            typer.echo(format_table(headers, rows, left=(1, 2)))
    except KeyError as exc:
        raise _fail(str(exc.args[0])) from exc
    finally:
        engine.close()


@app.command("reconcile")
def reconcile_cmd(
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    bills_dir: Annotated[
        Path, typer.Option(help="Directory of utility bill CSVs.")
    ] = DEFAULT_BILLS,
) -> None:
    """Compare the engine's bills with utility bills; flag differences above $1.

    Also lists engine cycles with no utility bill and utility bills with no engine cycle. The
    bundled fixtures are the engine's own bills with one planted error, not independent data.
    """
    engine = _engine(db, tariff)
    try:
        engine_bills = engine.all_bills()
    finally:
        engine.close()
    try:
        utility = load_utility_bills(bills_dir)
    except (FileNotFoundError, ValueError) as exc:
        raise _fail(str(exc)) from exc
    findings = reconcile(engine_bills, utility)
    typer.echo(f"Compared {len(utility)} utility bills with {len(engine_bills)} engine bills.")
    if not findings:
        typer.echo("No bill differs by more than $1.00.")
        return
    typer.echo(f"{len(findings)} bill(s) differ by more than $1.00:")
    for f in findings:
        typer.echo(
            f"  {f.store} read {f.read_date.isoformat()}: engine ${_money(f.engine_total)},"
            f" utility ${_money(f.utility_total)} (difference ${_money(f.amount)})"
        )
        for d in f.differences:
            typer.echo(
                f"    differing determinant: {d.determinant}"
                f" (engine {d.engine:,.3f}, utility {d.utility:,.3f})"
            )
    raise typer.Exit(1)


@app.command("export-pbi")
def export_pbi(
    db: DbOption = DEFAULT_DB,
    tariff: TariffOption = DEFAULT_TARIFF,
    out: Annotated[Path, typer.Option(help="Output folder.")] = Path("powerbi/data"),
) -> None:
    """Write the CSV tables the Power BI model imports."""
    engine = _engine(db, tariff)
    try:
        paths = write_tables(engine, out)
    finally:
        engine.close()
    for path in paths:
        typer.echo(f"{path}  ({path.stat().st_size:,} bytes)")


@app.command("validate-pbi")
def validate_pbi(
    project: Annotated[Path, typer.Option(help="Folder holding StoreEnergy.pbip.")] = Path(
        "powerbi"
    ),
) -> None:
    """Statically validate the Power BI project against the data and the metric registry."""
    result = validate_project(project)
    if not result.ok:
        typer.echo(f"validate-pbi: {len(result.errors)} problem(s)", err=True)
        for error in result.errors:
            typer.echo(f"  - {error}", err=True)
        raise typer.Exit(1)
    typer.echo(f"validate-pbi: {project / 'StoreEnergy.pbip'}")
    for line in result.summary:
        typer.echo(f"  {line}")
    typer.echo("OK")
