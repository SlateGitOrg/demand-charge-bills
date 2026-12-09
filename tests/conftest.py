from __future__ import annotations

import re
from pathlib import Path

import pytest

from demand_charge_bills.engine import Engine
from demand_charge_bills.generator import generate
from demand_charge_bills.meter import write_database
from demand_charge_bills.tariff import Tariff

from .helpers import ROOT, default_tariff


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def tariff() -> Tariff:
    return default_tariff()


@pytest.fixture(scope="session")
def db_path(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("meter") / "demand-charge-bills.duckdb"
    write_database(path, generate())
    return path


@pytest.fixture(scope="session")
def engine(db_path, tariff):
    eng = Engine.open(db_path, tariff)
    yield eng
    eng.close()


def squash(text: str) -> str:
    """Strip ANSI codes and collapse whitespace so CLI assertions do not depend on the terminal."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    return " ".join(text.split())
