"""Catalogue footprints, component stamping and refresh CLI messages."""

from __future__ import annotations

import pytest

from precis.vendor import catalog
from precis_pcb import footprint
from precis_pcb.cli import pcb as pcb_cli


# ── footprint cache (Flow B, fake fetcher) ───────────────────────────
def test_footprint_cache_fetches_once(host):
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
    host.catalog.put_footprint("C9001", data)
    cached = host.catalog.footprint("C9001")
    assert cached is not None and cached["source"] == "fake"


# ── auto-stamp a catalog part onto a component ───────────────────────
def test_component_auto_stamps_footprint_from_catalog(handler, design, seed_parts):
    seed_parts(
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
    handler.put(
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
    c1 = next(i for i in design("b").board["components"] if i["refdes"] == "C1")
    assert c1["part"] == "C3003"
    assert c1["footprint"] == "0402"  # stamped from the catalog


# ── the `precis pcb refresh-parts` CLI verb (gr264357 §1) ──────────────
class _NoCredsClient:
    available = False

    def __init__(self, *, store=None):
        del store


class _CredsClient:
    available = True

    def __init__(self, *, store=None):
        del store


def test_cli_refresh_default_raises_cleanly_with_no_source_configured(monkeypatch):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _NoCredsClient)
    monkeypatch.delenv("PRECIS_JLCPARTS_DUMP_PATH", raising=False)

    with pytest.raises(SystemExit) as excinfo:
        pcb_cli._refresh_default(None, page_size=100, row_limit=None)
    assert "no JLCPCB API credentials" in str(excinfo.value)


def test_cli_refresh_from_api_requires_credentials(monkeypatch):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _NoCredsClient)

    with pytest.raises(SystemExit) as excinfo:
        pcb_cli._refresh_from_api(None, page_size=100, row_limit=None)
    assert "no JLCPCB API credentials" in str(excinfo.value)


def test_cli_refresh_from_api_surfaces_permission_error_cleanly(monkeypatch):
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
        pcb_cli._refresh_from_api(None, page_size=100, row_limit=None)
    assert "console scope not granted" in str(excinfo.value)


def test_cli_refresh_from_api_prints_source_and_counts(monkeypatch, capsys):
    monkeypatch.setattr("precis.vendor.jlc_api.JlcApiClient", _CredsClient)

    def _fake_run_parts_refresh_pass(store, **_kw):
        del store
        return {"claimed": 3, "ok": 3, "failed": 0, "restocked": 1}

    monkeypatch.setattr(
        "precis.workers.parts_refresh.run_parts_refresh_pass",
        _fake_run_parts_refresh_pass,
    )

    pcb_cli._refresh_from_api(None, page_size=100, row_limit=None)
    out = capsys.readouterr().out
    assert "source=jlcpcb-api" in out and "upserted=3" in out and "restocked=1" in out
