"""PCB availability against a local download and a fake live JLCPCB transport."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from precis_pcb import catalog, jlc_api, jlc_library
from tests.catalog_rows import write_part

#: The same part as the Open API's getComponentDetailByCode returns it.
API_C2655145 = {
    "componentCode": "C2655145",
    "manufacturer": "AMS",
    "mfrPartNumber": "AS7341-DLGT",
    "description": "Ambient Light Sensors ROHS",
    "basic": False,
    "stockCount": 492,
    "componentSpecificationEn": "OLGA-8(2x3.1)",
}


@pytest.fixture
def creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(jlc_api.APP_ID_SECRET, "test-app-id")
    monkeypatch.setenv(jlc_api.ACCESS_KEY_SECRET, "test-access-key")
    monkeypatch.setenv(jlc_api.SECRET_KEY_SECRET, "test-secret-key")


def _api_client(rows_by_code, calls=None, *, status=200):
    """A credentialed ``JlcApiClient`` whose wire is a fake: each request's
    ``componentCodes`` are answered from ``rows_by_code`` (absent -> empty
    list = a real miss), or with ``status`` when it isn't 200."""

    def send(method, path, headers, body):
        codes = json.loads(body)["componentCodes"]
        if calls is not None:
            calls.extend(codes)
        if status != 200:
            return httpx.Response(status, text="boom")
        rows = [rows_by_code[c] for c in codes if c in rows_by_code]
        return httpx.Response(
            200, json={"data": {"componentDetailResponseVOList": rows}}
        )

    return jlc_api.JlcApiClient(
        send=send, sleep=lambda _s: None, pace=lambda _name: None
    )


# ── view='availability' (EOL sweep) ──────────────────────────────────


def _board(make_design, slug, parts):
    make_design(
        slug,
        {
            "nets": [],
            "connections": [],
            "components": [
                {"refdes": refdes, "part": lcsc, "pins": [{"name": "1"}]}
                for refdes, lcsc in parts.items()
            ],
        },
        via_put=False,
    )


def _live_refresh(client, monkeypatch):
    monkeypatch.setattr(jlc_library, "_partdetail_get", lambda url: "")

    monkeypatch.setattr(jlc_api, "JlcApiClient", lambda: client)


def test_availability_view_sweeps_stale_rows_live(
    handler, seed_parts, make_design, monkeypatch, creds
):

    seed_parts(
        [
            {
                "lcsc": "C25804",
                "mfr_part": "0603WAF1002T5E",
                "description": "10k 0603",
                "basic": True,
                "stock": 1000,
                "price": [{"qFrom": 1, "qTo": None, "price": 0.001}],
            },
            # Stale catalog row — gets re-checked live.
            {
                "lcsc": "C2655145",
                "mfr_part": "OLD-ALS",
                "stock": 3,
                "refreshed_at": datetime.now(UTC) - timedelta(days=2),
            },
        ]
    )
    # A previous live hit on this old download is still fresh.
    first_client = _api_client(
        {"C25804": {"componentCode": "C25804", "stockCount": 1000}}
    )
    with monkeypatch.context() as patch:
        _live_refresh(first_client, patch)
        assert catalog.refresh("C25804") == "hit"
    _board(
        make_design,
        "sweep",
        {
            "U1": "C2655145",  # stale row → live hit, re-catalogued
            "R1": "C25804",  # fresh row → no fetch
            "R2": "C99999999",  # uncatalogued → live probed, misses
            "J1": None,  # no LCSC number at all
        },
    )
    fetched: list[str] = []
    client = _api_client({"C2655145": API_C2655145}, fetched)
    _live_refresh(client, monkeypatch)
    body = handler.get(id="sweep", view="availability").body
    # The live pass refreshed only the stale/absent rows.
    assert "C25804" not in fetched  # fresh row: untouched
    assert set(fetched) == {"C2655145", "C99999999"}
    assert "2 re-catalogued" in body or "1 re-catalogued" in body
    # C2655145's refreshed row shows live data; C99999999 is named absent.
    assert "AS7341-DLGT" in body and "492" in body
    assert "absent from jlcpcb.com" in body  # R2's line
    assert "no LCSC number" in body  # J1's line


def test_availability_view_renders_lifecycle_signals(handler, seed_parts, make_design):

    seed_parts(
        [
            {
                "lcsc": "C2177020",
                "mfr_part": "CBR06C999B5GAC",
                "stock": 0,
                "params": {
                    "_lifecycle": {"merged": "C9001", "alts": "C111,C222", "loss": 4}
                },
            }
        ]
    )
    _board(make_design, "eol", {"R1": "C2177020"})
    body = handler.get(id="eol", view="availability").body
    assert "merged→C9001" in body
    assert "alts C111,C222" in body
    assert "stock-loss 4" in body  # warehouse write-offs, self-explaining
    assert "stock 0" in body
    assert "ext" in body  # library class column


def test_availability_lib_survives_a_live_refresh(
    handler, seed_parts, make_design, monkeypatch, creds
):
    """gr495286: a Basic part's ``lib`` cell must stay ``basic`` after the
    stale-row live refresh — the detail endpoint spells the class
    ``libraryType``, which ``normalize_api_row`` used to drop, writing
    ``basic=False`` over the catalog's flag."""

    write_part(
        "C1525",
        {
            "stock": 5,
            "basic": True,
            "refreshed_at": datetime.now(UTC) - timedelta(days=2),
        },
    )
    _board(make_design, "libflag", {"C1": "C1525"})
    client = _api_client(
        {"C1525": {"componentCode": "C1525", "libraryType": "base", "stockCount": 42}}
    )
    _live_refresh(client, monkeypatch)
    body = handler.get(id="libflag", view="availability").body
    assert "\tbasic\t" in body
    assert "\text\t" not in body


def test_availability_live_refresh_is_bounded(
    handler, seed_parts, make_design, monkeypatch, creds
):

    parts: dict[str, str | None] = {f"U{i}": f"C9{i:07d}" for i in range(15)}
    _board(make_design, "fat", parts)
    calls: list[str] = []
    client = _api_client({}, calls)
    _live_refresh(client, monkeypatch)
    body = handler.get(id="fat", view="availability").body
    assert len(calls) == jlc_api._LIVE_BATCH_MAX  # 12, not 15
    assert "skipped (bounded)" in body
    assert body.count("not in catalog") >= 3


def test_refresh_reports_vendor_error(monkeypatch, creds):
    client = _api_client({}, status=403)
    _live_refresh(client, monkeypatch)
    assert catalog.refresh("C1234").startswith("error: ")
    assert catalog.part("C1234") is None


def test_refresh_requires_all_credentials(monkeypatch):
    for name in (
        jlc_api.APP_ID_SECRET,
        jlc_api.ACCESS_KEY_SECRET,
        jlc_api.SECRET_KEY_SECRET,
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(catalog.Unavailable) as exc:
        catalog.refresh("C1234")
    assert exc.value.code == "Unavailable"
    assert "JLCPCB_APP_ID, JLCPCB_ACCESS_KEY and JLCPCB_SECRET_KEY" in exc.value.hint
