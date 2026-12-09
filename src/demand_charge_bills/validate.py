"""Static validation of the Power BI project against the exported data and the metric registry.

Power BI cannot run in CI, so these checks stand in for opening the file: every reference in
the TMDL semantic model and the PBIR report must resolve, the CSV files must match the declared
columns and types, the measures must be the registered ones, and demand (kW) columns must only
ever be aggregated with MAX or MAXX.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .metrics import METRICS
from .schema import is_kw_column

DATA_TYPES = {"string", "int64", "double", "dateTime", "boolean"}
ALLOWED_KW_FUNCTIONS = {"MAX", "MAXX"}
# QueryAggregateFunction in the Power BI semantic query schema (semanticQuery 1.2.0):
# 0 Sum, 1 Average, 2 Distinct count, 3 Min, 4 Max, 5 Count of non-null values, 6 Median.
MAX_AGGREGATION_CODE = 4
VISUAL_TYPES = {
    "card",
    "slicer",
    "tableEx",
    "lineChart",
    "barChart",
    "clusteredColumnChart",
    "clusteredBarChart",
    "columnChart",
    "lineClusteredColumnComboChart",
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
_INT_RE = re.compile(r"^-?\d+$")
_COLUMN_REF_RE = re.compile(r"('[^']+'|[A-Za-z_][A-Za-z0-9_]*)\[([^\]]+)\]")
_MEASURE_REF_RE = re.compile(r"\[([^\]]+)\]")
_CSV_NAME_RE = re.compile(r'"([A-Za-z0-9_]+\.csv)"')


@dataclass
class Column:
    name: str
    data_type: str = ""
    summarize_by: str = ""
    source_column: str = ""


@dataclass
class Measure:
    name: str
    expression: str


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)
    measures: list[Measure] = field(default_factory=list)
    csv_files: list[str] = field(default_factory=list)


@dataclass
class Relationship:
    name: str
    from_column: str
    to_column: str


@dataclass
class Model:
    tables: dict[str, Table]
    relationships: list[Relationship]


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


# --- TMDL parsing -------------------------------------------------------------------------


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == "'" and name[-1] == "'":
        return name[1:-1].replace("''", "'")
    return name


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip("\t"))


def parse_table(text: str) -> Table:
    """Parse one TMDL table file: columns, single-line measures and the CSV the partition reads."""
    table: Table | None = None
    column: Column | None = None
    in_partition = False
    for line in text.splitlines():
        if not line.strip():
            continue
        depth = _indent(line)
        body = line.strip()
        if depth == 0:
            if body.startswith("table "):
                table = Table(_unquote(body[len("table ") :]))
            column = None
            in_partition = False
            continue
        if table is None:
            continue
        if depth == 1:
            column = None
            in_partition = False
            if body.startswith("column "):
                column = Column(_unquote(body[len("column ") :]))
                table.columns.append(column)
            elif body.startswith("measure "):
                head, _, expression = body[len("measure ") :].partition(" = ")
                table.measures.append(Measure(_unquote(head), expression.strip()))
            elif body.startswith("partition "):
                in_partition = True
        elif depth == 2 and column is not None:
            key, _, value = body.partition(":")
            value = value.strip()
            if key == "dataType":
                column.data_type = value
            elif key == "summarizeBy":
                column.summarize_by = value
            elif key == "sourceColumn":
                column.source_column = value
        if in_partition:
            table.csv_files.extend(_CSV_NAME_RE.findall(body))
    if table is None:
        raise ValueError("no table declaration found")
    return table


def parse_relationships(text: str) -> list[Relationship]:
    found: list[Relationship] = []
    name = ""
    props: dict[str, str] = {}

    def flush() -> None:
        if name:
            found.append(Relationship(name, props.get("fromColumn", ""), props.get("toColumn", "")))

    for line in text.splitlines():
        if not line.strip():
            continue
        if _indent(line) == 0 and line.startswith("relationship "):
            flush()
            name = line[len("relationship ") :].strip()
            props = {}
        elif _indent(line) >= 1:
            key, _, value = line.strip().partition(":")
            props[key] = value.strip()
    flush()
    return found


def load_model(model_dir: Path) -> Model:
    definition = model_dir / "definition"
    tables: dict[str, Table] = {}
    for path in sorted((definition / "tables").glob("*.tmdl")):
        table = parse_table(path.read_text(encoding="utf-8"))
        tables[table.name] = table
    rel_path = definition / "relationships.tmdl"
    relationships = (
        parse_relationships(rel_path.read_text(encoding="utf-8")) if rel_path.exists() else []
    )
    return Model(tables, relationships)


# --- DAX checks ---------------------------------------------------------------------------


def enclosing_function(expression: str, position: int) -> str | None:
    """Name of the innermost function call that contains `position`, upper-cased."""
    depth = 0
    for i in range(position - 1, -1, -1):
        char = expression[i]
        if char == ")":
            depth += 1
        elif char == "(":
            if depth == 0:
                match = re.search(r"([A-Za-z_][A-Za-z0-9_.]*)\s*$", expression[:i])
                return match.group(1).upper() if match else None
            depth -= 1
    return None


def _normalise(expression: str) -> str:
    return " ".join(expression.split())


def check_measure_references(model: Model, errors: list[str]) -> None:
    measure_names = {m.name for t in model.tables.values() for m in t.measures}
    for table in model.tables.values():
        for measure in table.measures:
            for ref_table, ref_column in _COLUMN_REF_RE.findall(measure.expression):
                ref_table = _unquote(ref_table)
                if ref_table not in model.tables:
                    errors.append(f"measure '{measure.name}' references unknown table {ref_table}")
                elif ref_column not in {c.name for c in model.tables[ref_table].columns}:
                    errors.append(
                        f"measure '{measure.name}' references missing column"
                        f" {ref_table}[{ref_column}]"
                    )
            bare = _COLUMN_REF_RE.sub("", measure.expression)
            for ref in _MEASURE_REF_RE.findall(bare):
                if ref not in measure_names:
                    errors.append(f"measure '{measure.name}' references unknown measure [{ref}]")


def check_kw_lint(model: Model, errors: list[str]) -> int:
    """kW columns do not summarise, and DAX touches them only through MAX or MAXX."""
    count = 0
    for table in model.tables.values():
        for column in table.columns:
            if is_kw_column(column.name):
                count += 1
                if column.summarize_by != "none":
                    errors.append(
                        f"kW column {table.name}[{column.name}] must have summarizeBy: none"
                        f" (found {column.summarize_by or 'default'})"
                    )
    for table in model.tables.values():
        for measure in table.measures:
            for match in _COLUMN_REF_RE.finditer(measure.expression):
                if not is_kw_column(match.group(2)):
                    continue
                function = enclosing_function(measure.expression, match.start())
                if function not in ALLOWED_KW_FUNCTIONS:
                    errors.append(
                        f"measure '{measure.name}' aggregates kW column {match.group(0)}"
                        f" with {function or 'no function'}; only MAX or MAXX is allowed"
                    )
    return count


def check_registry(model: Model, errors: list[str]) -> int:
    declared = {m.name: m for t in model.tables.values() for m in t.measures}
    registered = {m.name: m for m in METRICS}
    for name in sorted(set(declared) - set(registered)):
        errors.append(f"measure '{name}' is not in the registry (demand_charge_bills/metrics.py)")
    for name in sorted(set(registered) - set(declared)):
        errors.append(f"registered measure '{name}' is missing from the model")
    for name in sorted(set(declared) & set(registered)):
        if _normalise(declared[name].expression) != _normalise(registered[name].dax):
            errors.append(
                f"measure '{name}' differs from the registry: model has"
                f" `{_normalise(declared[name].expression)}`, registry has"
                f" `{_normalise(registered[name].dax)}`"
            )
    return len(declared)


# --- Data checks --------------------------------------------------------------------------


def _value_ok(data_type: str, value: str) -> bool:
    if data_type == "string":
        return True
    if data_type == "int64":
        return bool(_INT_RE.match(value))
    if data_type == "double":
        try:
            float(value)
        except ValueError:
            return False
        return True
    if data_type == "dateTime":
        return bool(_DATE_RE.match(value) or _DATETIME_RE.match(value))
    if data_type == "boolean":
        return value in {"true", "false"}
    return False


def check_data(model: Model, data_dir: Path, errors: list[str]) -> dict[str, list[dict[str, str]]]:
    rows_by_table: dict[str, list[dict[str, str]]] = {}
    for table in model.tables.values():
        for column in table.columns:
            if column.data_type not in DATA_TYPES:
                errors.append(
                    f"{table.name}[{column.name}] has unknown dataType {column.data_type!r}"
                )
        expected = f"{table.name}.csv"
        if table.csv_files != [expected]:
            errors.append(
                f"{table.name}: partition must read exactly {expected}, found {table.csv_files}"
            )
        path = data_dir / expected
        if not path.exists():
            errors.append(f"{table.name}: {expected} is missing from {data_dir}")
            continue
        with open(path, newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            header = next(reader, [])
            wanted = [c.source_column or c.name for c in table.columns]
            if header != wanted:
                missing = [c for c in wanted if c not in header]
                extra = [c for c in header if c not in wanted]
                errors.append(
                    f"{expected}: header does not match the model; missing {missing or 'none'},"
                    f" extra {extra or 'none'}"
                )
                continue
            rows = []
            for line_no, values in enumerate(reader, start=2):
                if len(values) != len(header):
                    errors.append(f"{expected}:{line_no}: expected {len(header)} fields")
                    break
                row = dict(zip(header, values, strict=True))
                for column in table.columns:
                    value = row[column.source_column or column.name]
                    if not _value_ok(column.data_type, value):
                        errors.append(
                            f"{expected}:{line_no}: {column.name}={value!r}"
                            f" is not {column.data_type}"
                        )
                        break
                else:
                    rows.append(row)
                    continue
                break
            rows_by_table[table.name] = rows
    return rows_by_table


def check_relationships(
    model: Model, rows: dict[str, list[dict[str, str]]], errors: list[str]
) -> None:
    for rel in model.relationships:
        ends = []
        for ref in (rel.from_column, rel.to_column):
            table_name, _, column_name = ref.partition(".")
            table = model.tables.get(table_name)
            if table is None or column_name not in {c.name for c in table.columns}:
                errors.append(f"relationship {rel.name}: {ref} does not resolve")
            ends.append((table_name, column_name))
        if len(ends) == 2 and all(t in rows for t, _ in ends):
            (one_table, one_col), (many_table, many_col) = ends[1], ends[0]
            keys = [r[one_col] for r in rows[one_table]]
            if len(keys) != len(set(keys)):
                errors.append(f"relationship {rel.name}: {one_table}[{one_col}] is not unique")
            known = set(keys)
            orphans = {r[many_col] for r in rows[many_table]} - known
            if orphans:
                errors.append(
                    f"relationship {rel.name}: {len(orphans)} value(s) in"
                    f" {many_table}[{many_col}] have no match, e.g. {sorted(orphans)[0]!r}"
                )


# --- Report checks ------------------------------------------------------------------------


def _walk(node: object):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _field_ref(node: dict, kind: str) -> tuple[str, str] | None:
    inner = node.get(kind)
    if not isinstance(inner, dict):
        return None
    entity = inner.get("Expression", {}).get("SourceRef", {}).get("Entity")
    prop = inner.get("Property")
    if isinstance(entity, str) and isinstance(prop, str):
        return entity, prop
    return None


def filter_reach(model: Model) -> dict[str, set[str]]:
    """Tables each table filters, given single-direction many-to-one relationships.

    A relationship filters from its one side (`toColumn`) to its many side (`fromColumn`), so a
    row of a fact table never filters the dimension or the other facts it points at.
    """
    edges: dict[str, set[str]] = {name: {name} for name in model.tables}
    for rel in model.relationships:
        one, many = rel.to_column.partition(".")[0], rel.from_column.partition(".")[0]
        if one in edges and many in model.tables:
            edges[one].add(many)
    changed = True
    while changed:
        changed = False
        for reach in edges.values():
            grown = set().union(*(edges.get(t, {t}) for t in reach)) - reach
            if grown:
                reach |= grown
                changed = True
    return edges


def check_report(report_dir: Path, model: Model, errors: list[str]) -> tuple[int, int, int]:
    """Return (pages, visuals, resolved bindings)."""
    definition = report_dir / "definition"
    pages_file = definition / "pages" / "pages.json"
    if not pages_file.exists():
        errors.append(f"report: {pages_file.name} is missing")
        return 0, 0, 0
    order = json.loads(pages_file.read_text(encoding="utf-8")).get("pageOrder", [])
    page_dirs = sorted(p.name for p in (definition / "pages").iterdir() if p.is_dir())
    if sorted(order) != page_dirs:
        errors.append(f"report: pageOrder {sorted(order)} does not match page folders {page_dirs}")
    columns = {(t.name, c.name) for t in model.tables.values() for c in t.columns}
    measures = {(t.name, m.name) for t in model.tables.values() for m in t.measures}
    measure_table = {m.name: t.name for t in model.tables.values() for m in t.measures}
    reach = filter_reach(model)
    visuals = bindings = 0
    for page in page_dirs:
        page_json = definition / "pages" / page / "page.json"
        if not page_json.exists():
            errors.append(f"report: page {page} has no page.json")
            continue
        for path in sorted((definition / "pages" / page / "visuals").glob("*/visual.json")):
            visuals += 1
            spec = json.loads(path.read_text(encoding="utf-8"))
            visual_type = spec.get("visual", {}).get("visualType")
            where = f"{page}/{path.parent.name}"
            if visual_type not in VISUAL_TYPES:
                errors.append(f"report: {where} has unsupported visualType {visual_type!r}")
            column_tables: set[str] = set()
            measure_names: set[str] = set()
            for node in _walk(spec):
                column = _field_ref(node, "Column")
                measure = _field_ref(node, "Measure")
                if column is not None:
                    bindings += 1
                    column_tables.add(column[0])
                    if column not in columns:
                        errors.append(
                            f"report: {where} binds missing column {column[0]}[{column[1]}]"
                        )
                if measure is not None:
                    bindings += 1
                    measure_names.add(measure[1])
                    if measure not in measures:
                        errors.append(f"report: {where} binds missing measure {measure[1]}")
                aggregation = node.get("Aggregation")
                if isinstance(aggregation, dict):
                    target = _field_ref(aggregation.get("Expression", {}), "Column")
                    if (
                        target is not None
                        and is_kw_column(target[1])
                        and aggregation.get("Function") != MAX_AGGREGATION_CODE
                    ):
                        errors.append(
                            f"report: {where} aggregates kW column {target[0]}[{target[1]}]"
                            " with something other than Max"
                        )
            for name in sorted(measure_names):
                home = measure_table.get(name)
                for table in sorted(column_tables):
                    if home and table in reach and home not in reach[table]:
                        errors.append(
                            f"report: {where} puts {table} columns next to measure '{name}'"
                            f" ({home}); {table} does not filter {home}, so every row would show"
                            " the same total"
                        )
    return len(page_dirs), visuals, bindings


# --- Entry point --------------------------------------------------------------------------


def validate_project(
    project_dir: str | Path, data_dir: str | Path | None = None
) -> ValidationResult:
    """Validate `<project_dir>/StoreEnergy.pbip` and everything it points to."""
    project = Path(project_dir)
    data = Path(data_dir) if data_dir else project / "data"
    result = ValidationResult()
    errors = result.errors

    pbip = project / "StoreEnergy.pbip"
    if not pbip.exists():
        errors.append(f"{pbip} is missing")
        return result
    artifacts = json.loads(pbip.read_text(encoding="utf-8")).get("artifacts", [])
    report_rel = next((a["report"]["path"] for a in artifacts if "report" in a), None)
    if report_rel is None or not (project / report_rel).is_dir():
        errors.append(f".pbip report path {report_rel!r} does not exist")
        return result
    report_dir = project / report_rel
    pbir = report_dir / "definition.pbir"
    model_rel = (
        json.loads(pbir.read_text(encoding="utf-8"))
        .get("datasetReference", {})
        .get("byPath", {})
        .get("path")
        if pbir.exists()
        else None
    )
    model_dir = (report_dir / model_rel).resolve() if model_rel else None
    if model_dir is None or not (model_dir / "definition").is_dir():
        errors.append("definition.pbir does not point at a semantic model definition folder")
        return result

    model = load_model(model_dir)
    columns = sum(len(t.columns) for t in model.tables.values())
    rows = check_data(model, data, errors)
    check_relationships(model, rows, errors)
    measure_count = check_registry(model, errors)
    check_measure_references(model, errors)
    kw_columns = check_kw_lint(model, errors)
    pages, visuals, bindings = check_report(report_dir, model, errors)

    csv_rows = sum(len(r) for r in rows.values())
    result.summary = [
        f"tables         {len(model.tables)} ({csv_rows} CSV rows checked)",
        f"columns        {columns} (headers and types match the CSV files)",
        f"relationships  {len(model.relationships)} (keys resolve and are unique on the one side)",
        f"measures       {measure_count} (names and DAX match the registry)",
        f"kW lint        {kw_columns} kW columns summarizeBy none; measures use MAX or MAXX only",
        f"report         {pages} pages, {visuals} visuals, {bindings} field bindings resolved",
    ]
    return result
