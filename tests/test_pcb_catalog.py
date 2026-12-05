"""Parts catalog — normalizer (pure) + import /
turnover / selector / footprint cache / auto-stamp / sqlite refresh (DB) /
staging+swap bulk reload / the `precis pcb refresh-parts` CLI verb / the
`parts_refresh` worker pass (gr264357: wiring the catalog ingest at all).
"""

from __future__ import annotations

import sqlite3

import pytest

from precis.dispatch import Hub
from precis.handlers.part import PartHandler
from precis.vendor import catalog
from precis_pcb import footprint
from precis_pcb.cli import pcb as pcb_cli
from precis_pcb.handler import PcbHandler


# ── DB: import + selector + turnover ─────────────────────────────────
@pytest.fixture
def part(store):
    return PartHandler(hub=Hub(store=store))


@pytest.fixture
def pcb(store):
    return PcbHandler(hub=Hub(store=store))


# ── footprint cache (Flow B, fake fetcher) ───────────────────────────
def test_footprint_cache_fetches_once(store):
    calls = []

    def fake(lcsc):
        calls.append(lcsc)
        return {
            "pads": [{"n": "1"}],
            "pin_map": {"1": "A"},
            "courtyard": {"w": 1.0, "h": 0.5},
            "source": "fake",
        }

    data = footprint.fetch_footprint(" c9001 ", fetcher=fake)
    assert data is not None and calls == ["C9001"]  # normalized C-number
    store.part_footprint_put("C9001", data)
    cached = store.part_footprint_get("C9001")
    assert cached is not None and cached["source"] == "fake"


# ── auto-stamp a catalog part onto a component ───────────────────────
def test_component_auto_stamps_footprint_from_catalog(store, pcb):
    store.parts_import(
        [
            catalog.normalize_jlcparts_row(
                {
                    "lcsc": 3003,
                    "description": "100nF 0402",
                    "basic": 1,
                    "stock": 9000,
                    "package": "0402",
                }
            )
        ]
    )
    # the LLM picks the part by C-number only — footprint/height get stamped
    pcb.put(
        id="b",
        args={
            "components": [
                {
                    "refdes": "C1",
                    "label": "100nF",
                    "part": "C3003",
                    "pins": [{"name": "1"}, {"name": "2"}],
                }
            ]
        },
    )
    ref = store.get_ref(kind="pcb", id="b")
    loaded = store.pcb_load(ref.id)
    c1 = next(i for i in loaded["instances"] if i["refdes"] == "C1")
    assert c1["part_lcsc"] == "C3003"
    assert c1["footprint"] == "0402"  # stamped from the catalog


def _write_jlcparts_sqlite(path, rows: list[tuple]) -> None:
    """Minimal jlcparts ``cache.sqlite3`` fixture — one ``components`` table,
    the columns :func:`test_refresh_from_sqlite` uses. Shared by the
    staging+swap and CLI tests below."""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE components (lcsc INTEGER, manufacturer TEXT, mfr TEXT, "
        "description TEXT, basic INTEGER, stock INTEGER, package TEXT, "
        "datasheet TEXT, price TEXT, extra TEXT)"
    )
    conn.executemany("INSERT INTO components VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


# ── the `precis pcb refresh-parts` CLI verb (gr264357 §1) ──────────────
class _NoCredsClient:
    available = False

    def __init__(self, *, store=None):
        del store


class _CredsClient:
    available = True

    def __init__(self, *, store=None):
        del store


def test_cli_refresh_default_falls_back_to_sqlite_without_credentials(
    store, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _NoCredsClient)
    db = tmp_path / "cache.sqlite3"
    _write_jlcparts_sqlite(
        db,
        [
            (
                55005,
                "Yageo",
                "RC0603",
                "10k 0603 resistor",
                1,
                42,
                "0603",
                "http://x",
                "[]",
                "{}",
            )
        ],
    )
    monkeypatch.setenv("PRECIS_JLCPARTS_DUMP_PATH", str(db))

    pcb_cli._refresh_default(store, page_size=100, row_limit=None)

    out = capsys.readouterr().out
    assert "no JLCPCB API credentials" in out
    assert "falling back" in out
    assert store.part_row("C55005") is not None


def test_cli_refresh_default_raises_cleanly_with_no_source_configured(
    store, monkeypatch
):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _NoCredsClient)
    monkeypatch.delenv("PRECIS_JLCPARTS_DUMP_PATH", raising=False)

    with pytest.raises(SystemExit) as excinfo:
        pcb_cli._refresh_default(store, page_size=100, row_limit=None)
    assert "no JLCPCB API credentials" in str(excinfo.value)


def test_cli_refresh_from_api_requires_credentials(store, monkeypatch):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _NoCredsClient)

    with pytest.raises(SystemExit) as excinfo:
        pcb_cli._refresh_from_api(store, page_size=100, row_limit=None)
    assert "no JLCPCB API credentials" in str(excinfo.value)


def test_cli_refresh_from_api_surfaces_permission_error_cleanly(store, monkeypatch):
    """A JLCPCB 403 must reach the operator as a clean ``SystemExit``
    message (see ``JlcPermissionError``'s module docstring), never a raw
    traceback that invites re-debugging the signing code."""
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _CredsClient)

    def _fake_run_parts_refresh_pass(store, **_kw):
        del store
        return {
            "claimed": 0,
            "ok": 0,
            "failed": 1,
            "error": "jlcpcb: console scope not granted",
        }

    monkeypatch.setattr(
        "precis.workers.parts_refresh.run_parts_refresh_pass",
        _fake_run_parts_refresh_pass,
    )

    with pytest.raises(SystemExit) as excinfo:
        pcb_cli._refresh_from_api(store, page_size=100, row_limit=None)
    assert "console scope not granted" in str(excinfo.value)


def test_cli_refresh_from_api_prints_source_and_counts(store, monkeypatch, capsys):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _CredsClient)

    def _fake_run_parts_refresh_pass(store, **_kw):
        del store
        return {"claimed": 3, "ok": 3, "failed": 0, "restocked": 1}

    monkeypatch.setattr(
        "precis.workers.parts_refresh.run_parts_refresh_pass",
        _fake_run_parts_refresh_pass,
    )

    pcb_cli._refresh_from_api(store, page_size=100, row_limit=None)
    out = capsys.readouterr().out
    assert "source=jlcpcb-api" in out and "upserted=3" in out and "restocked=1" in out


def test_cli_refresh_from_sqlite_uses_the_bulk_swap(store, tmp_path, capsys):
    db = tmp_path / "cache.sqlite3"
    _write_jlcparts_sqlite(
        db,
        [
            (
                77007,
                "Murata",
                "GRM1",
                "1uF 0402 capacitor",
                1,
                123,
                "0402",
                "http://x",
                "[]",
                "{}",
            )
        ],
    )
    pcb_cli._refresh_from_sqlite(store, str(db))
    out = capsys.readouterr().out
    assert "source=jlcparts-dump" in out and "loaded=1" in out
    assert store.part_row("C77007") is not None
