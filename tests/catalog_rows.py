"""Small jlcparts databases built from each test's own part rows."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime

import pytest

from precis_pcb import catalog


@pytest.fixture(autouse=True)
def jlcparts(tmp_path_factory, monkeypatch):
    directory = tmp_path_factory.mktemp("jlcparts")
    monkeypatch.setenv("PRECIS_PCB_JLCPARTS", str(directory))
    with closing(sqlite3.connect(directory / "cache.sqlite3")) as conn:
        conn.execute("""CREATE TABLE jlc_components (
            lcsc PRIMARY KEY, manufacturer, mfr, description, library_type,
            stock, price, attributes, package, datasheet, assembly_mode, present
        )""")
    # The frozen board recordings used symbolic supplier numbers. Give those
    # footprints numeric document names while preserving the recorded board IDs.
    original = catalog._footprint_name
    aliases = {"CREAL1": "C99000001", "CGHOST1": "C99000002"}
    monkeypatch.setattr(
        catalog, "_footprint_name", lambda n: original(aliases.get(n, n))
    )
    return directory


def write_part(number, row):
    path = catalog.jlcparts_path() / "cache.sqlite3"
    params = row.get("params")
    if row.get("height_mm") is not None and not catalog._height_mm(params):
        params = {**(params or {}), "Height": row["height_mm"]}
    prices = ",".join(
        f"{tier.get('qFrom', 1)}-{tier.get('qTo') or ''}:{tier['price']}"
        for tier in row.get("price") or []
    )
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO jlc_components VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                number,
                row.get("mfr"),
                row.get("mfr_part"),
                row.get("description"),
                "base" if row.get("basic") else "expand",
                row.get("stock"),
                prices,
                json.dumps(params),
                row.get("package"),
                row.get("datasheet_url"),
                "smtWeld",
            ),
        )
    if stamp := row.get("refreshed_at"):
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp)
        os.utime(path, (stamp.timestamp(), stamp.timestamp()))
