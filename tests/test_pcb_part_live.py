"""Live single-part fallback on a catalog miss (gr485250).

``get(kind='part', id='C…')`` on a part the jlcparts dump + library top-up
never carried asks the JLCPCB Open API (``getComponentDetailByCode`` via
:func:`precis.vendor.jlc_api.live_lookup`), upserts via ``parts_import`` and
returns the row; free-text search still uses the keyword listing
(:func:`precis.vendor.jlc_library.live_search`). No network here: the
``post=`` seam feeds canned listing envelopes and an injected
``JlcApiClient(send=...)`` feeds canned detail envelopes.
"""

from __future__ import annotations

import json

import httpx
import pytest

from precis.dispatch import Hub
from precis.vendor import jlc_api

#: Trimmed real row: keyword 'C2655145' → AS7341 DLGT (expand, stock 492).
C2655145 = {
    "componentCode": "C2655145",
    "componentLibraryType": "expand",
    "preferredComponentFlag": False,
    "stockCount": 492,
    "componentPrices": [
        {"startNumber": 1, "endNumber": 9, "productPrice": 7.9527},
        {"startNumber": 30, "endNumber": 99, "productPrice": 6.1518},
        {"startNumber": 104, "endNumber": -1, "productPrice": 5.5808},
    ],
    "componentBrandEn": "AMS",
    "componentModelEn": "AS7341-DLGT",
    "componentSpecificationEn": "OLGA-8(2x3.1)",
    "describe": "-30℃~+70℃ I2C OLGA-8(2x3.1) Ambient Light Sensors ROHS",
    "dataManualUrl": "https://www.lcsc.com/datasheet/x_C2655145.pdf",
    "lcscGoodsUrl": "https://www.lcsc.com/product-detail/_C2655145.html",
    "firstSortName": "Ambient Light Sensors",
    "secondSortName": "Sensors",
    "attributes": [
        {"attribute_name_en": "Voltage - Supply", "attribute_value_name": "1.7V~2V"}
    ],
}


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


@pytest.fixture(autouse=True)
def _fresh_live_cache():
    jlc_api.reset_live_cache()
    yield
    jlc_api.reset_live_cache()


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


def test_pcb_apply_normalizes_part_to_c_number(store):
    ref, _created, _counts = store.pcb_apply(
        slug="b-url",
        title="b",
        components=[
            {
                "refdes": "U1",
                "part": "https://jlcpcb.com/partdetail/AMS-AS7341DLGT/C2655145",
                "pins": [{"name": "1"}],
            },
            {"refdes": "R1", "part": "c25804", "pins": [{"name": "1"}]},
            {"refdes": "X1", "part": "WIDGET-NOT-CATALOG", "pins": [{"name": "1"}]},
        ],
        nets=[],
        connections=[],
    )
    design = store.pcb_load(ref.id)
    by_refdes = {i["refdes"]: i.get("part_lcsc") for i in design["instances"]}
    assert by_refdes["U1"] == "C2655145"
    assert by_refdes["R1"] == "C25804"
    assert by_refdes["X1"] == "WIDGET-NOT-CATALOG"  # untouched, not coerced


# ── view='availability' (EOL sweep) ──────────────────────────────────


def _board(store, slug: str, parts: dict[str, str | None]) -> int:
    ref, _created, _counts = store.pcb_apply(
        slug=slug,
        title=f"board {slug}",
        components=[
            {"refdes": refdes, "part_lcsc": lcsc, "pins": [{"name": "1"}]}
            for refdes, lcsc in parts.items()
        ],
        nets=[],
        connections=[],
    )
    return int(ref.id)


def _age_row(store, lcsc: str, days: int) -> None:
    with store.pool.connection() as conn:
        conn.execute(
            "UPDATE parts SET refreshed_at = now() - make_interval(days => %s) "
            "WHERE lcsc = %s",
            (days, lcsc),
        )


def test_availability_view_sweeps_stale_rows_live(store, creds):
    from precis_pcb.handler import PcbHandler

    store.parts_import(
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
            {"lcsc": "C2655145", "mfr_part": "OLD-ALS", "stock": 3},
        ]
    )
    _age_row(store, "C2655145", days=2)
    board = _board(
        store,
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
    pcb = PcbHandler(
        hub=Hub(store=store),
        live_refresh=lambda s, lcs: jlc_api.live_refresh_many(s, lcs, client=client),
    )
    body = pcb.get(id="sweep", view="availability").body
    # The live pass refreshed only the stale/absent rows.
    assert "C25804" not in fetched  # fresh row: untouched
    assert set(fetched) == {"C2655145", "C99999999"}
    assert "2 re-catalogued" in body or "1 re-catalogued" in body
    # C2655145's refreshed row shows live data; C99999999 is named absent.
    assert "AS7341-DLGT" in body and "492" in body
    assert "absent from jlcpcb.com" in body  # R2's line
    assert "no LCSC number" in body  # J1's line


def test_availability_view_renders_lifecycle_signals(store):
    from precis_pcb.handler import PcbHandler

    store.parts_import(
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
    _board(store, "eol", {"R1": "C2177020"})
    pcb = PcbHandler(hub=Hub(store=store), live_refresh=lambda *a, **k: {})
    body = pcb.get(id="eol", view="availability").body
    assert "merged→C9001" in body
    assert "alts C111,C222" in body
    assert "stock-loss 4" in body  # warehouse write-offs, self-explaining
    assert "stock 0" in body
    assert "ext" in body  # library class column


def test_availability_lib_survives_a_live_refresh(store, creds):
    """gr495286: a Basic part's ``lib`` cell must stay ``basic`` after the
    stale-row live refresh — the detail endpoint spells the class
    ``libraryType``, which ``normalize_api_row`` used to drop, writing
    ``basic=False`` over the catalog's flag."""
    from precis_pcb.handler import PcbHandler

    store.parts_import([{"lcsc": "C1525", "basic": True, "stock": 5}])
    _age_row(store, "C1525", days=2)
    _board(store, "libflag", {"C1": "C1525"})
    client = _api_client(
        {"C1525": {"componentCode": "C1525", "libraryType": "base", "stockCount": 42}}
    )
    pcb = PcbHandler(
        hub=Hub(store=store),
        live_refresh=lambda s, lcs: jlc_api.live_refresh_many(s, lcs, client=client),
    )
    body = pcb.get(id="libflag", view="availability").body
    assert "\tbasic\t" in body
    assert "\text\t" not in body


def test_availability_live_refresh_is_bounded(store, creds):
    from precis_pcb.handler import PcbHandler

    parts: dict[str, str | None] = {f"U{i}": f"C9{i:07d}" for i in range(15)}
    _board(store, "fat", parts)
    calls: list[str] = []
    client = _api_client({}, calls)
    pcb = PcbHandler(
        hub=Hub(store=store),
        live_refresh=lambda s, lcs: jlc_api.live_refresh_many(s, lcs, client=client),
    )
    body = pcb.get(id="fat", view="availability").body
    assert len(calls) == jlc_api._LIVE_BATCH_MAX  # 12, not 15
    assert "skipped (bounded)" in body
    assert body.count("not in catalog") >= 3
