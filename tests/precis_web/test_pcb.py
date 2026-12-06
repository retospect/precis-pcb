"""PCB browse tab — FakeStore degradation + document-host integration.

The board pane needs a placed+routed design (fab films); the schematic pane
must work on a freshly-authored netlist with no placement at all — that
asymmetry is asserted here.
"""

from __future__ import annotations

import pathlib
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from precis_web.app import create_app
from precis_web.config import WebConfig
from tests._static import PCB_STATIC
from tests.host_fixtures import capture_page, edit_design

# ── FakeStore degradation ────────────────────────────────────────────────


def test_pcb_index_redirects_to_drive_kind_pcb(client: TestClient) -> None:
    """``/pcb`` (the list) is retired into the unified Drive surface —
    it redirects to the ``kind=pcb`` facet preset, the same target
    ``_drive_back.html.j2``'s back-link uses. The workbench
    (``/pcb/{slug}`` and its SVG endpoints) is unaffected — see
    ``test_pcb_detail_404``
    below, which proves the ``{slug}`` route still resolves and isn't
    swallowed by this redirect."""
    r = client.get("/pcb", follow_redirects=False)
    assert r.status_code in (302, 307, 308)
    assert r.headers["location"] == "/drive?k=pcb&folder=*&sort=recency"


def test_pcb_detail_404(client: TestClient) -> None:
    r = client.get("/pcb/nope")
    assert r.status_code == 404
    assert "not found" in r.text.lower()


def test_pcb_svg_routes_404(client: TestClient) -> None:
    assert client.get("/pcb/nope/board.svg").status_code == 404
    assert client.get("/pcb/nope/schematic.svg").status_code == 404


# ── document-host integration ───────────────────────────────────────────────


@pytest.fixture
def pcb_client(runtime_with_store, tmp_path) -> TestClient:
    """Database client imported by the opt-in web recorder."""
    return TestClient(
        create_app(
            runtime=runtime_with_store,
            web_config=WebConfig(auth_required=False, corpus_dir=tmp_path),
        )
    )


def _seed(handler, slug: str = "web_pcb") -> None:
    handler.put(
        id=slug,
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "MCU-TINY",
                    "pins": [{"name": "1"}, {"name": "2"}, {"name": "3"}],
                },
                {
                    "refdes": "R1",
                    "label": "RES-0402-10k",
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
            ],
            "nets": [
                {"name": "GND", "class": "ground"},
                {"name": "SIG"},
            ],
            "connections": [
                {"net": "GND", "refdes": "U1", "pin": "2"},
                {"net": "GND", "refdes": "R1", "pin": "2"},
                {"net": "SIG", "refdes": "U1", "pin": "1"},
                {"net": "SIG", "refdes": "R1", "pin": "1"},
            ],
        },
    )


def test_detail_drc_tally_counts_only_error_severity_not_warn(
    web_client, handler
) -> None:
    """The vitals' DRC tally is meant to surface fab-blocking problems, not
    every finding on the board — a warn-severity finding must never inflate
    the count (a `==` -> `!=` flip on the severity filter would count the
    warning and, on this fixture, also drop the real error)."""
    _seed(handler, slug="web_mixed_severity")
    with edit_design(handler.host, "web_mixed_severity") as saved:
        saved.checks.append(
            {
                "run": "run1",
                "routes": None,
                "at": "2000-01-01T00:00:00+00:00",
                "for": saved.revision(),
                "findings": [
                    {
                        "rule": "clearance",
                        "severity": "error",
                        "objects": [],
                        "detail": "…",
                    },
                    {
                        "rule": "trace_width",
                        "severity": "warn",
                        "objects": [],
                        "detail": "…",
                    },
                ],
            }
        )
    r = web_client.get("/pcb/web_mixed_severity")
    assert r.status_code == 200
    assert "clearance" in r.text
    assert "trace_width" not in r.text


def test_schematic_focus_query_reaches_the_renderer(web_client, handler) -> None:
    """``schematic.svg?focus=<handle>`` enters focus mode server-side (the
    route threads it through the handler to the renderer). Without the query
    nothing is focused."""
    _seed(handler, slug="web_focus")
    plain = web_client.get("/pcb/web_focus/schematic.svg").text
    assert '<g class="sch-part" data-handle="U1"' in plain
    assert "focus U1" not in plain
    focused = web_client.get("/pcb/web_focus/schematic.svg?focus=U1").text
    assert '<g class="sch-part focused" data-handle="U1"' in focused
    assert "focus U1" in focused


def test_pin_toggles_the_lock_and_survives_a_reload(web_client, handler) -> None:
    """POST /pin locks a part's placement; the lock is a persisted column,
    so a fresh schematic GET (a reload) still shows the pushpin. Unpin
    clears it. This is the slice-1 pin-survives-reload exit."""
    _seed(handler, slug="web_pin")
    assert 'data-pinned="1"' not in web_client.get("/pcb/web_pin/schematic.svg").text

    r = web_client.post("/pcb/web_pin/pin", data={"refdes": "U1", "pinned": "1"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "refdes": "U1", "pinned": True}

    # a brand-new request (reload) still shows U1 pinned
    svg = web_client.get("/pcb/web_pin/schematic.svg").text
    assert 'data-handle="U1" data-pcb-part="U1" data-pinned="1"' in svg
    assert 'data-handle="R1" data-pcb-part="R1" data-pinned' not in svg

    r = web_client.post("/pcb/web_pin/pin", data={"refdes": "U1", "pinned": "0"})
    assert r.status_code == 200 and r.json()["pinned"] is False
    assert 'data-pinned="1"' not in web_client.get("/pcb/web_pin/schematic.svg").text


def test_sheet_tabs_name_their_groups_parts(web_client, handler) -> None:
    """gr520805: a sheet tab's tooltip names the parts its placement
    group holds; the overview tab names the ungrouped parts that live
    only there, or says the overview holds every group when none are
    ungrouped."""
    handler.put(
        id="web_sheets",
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "MCU",
                    "pins": [{"name": "1"}],
                    "group": "hdr",
                },
                {
                    "refdes": "R1",
                    "label": "RES",
                    "pins": [{"name": "1"}],
                    "group": "hdr",
                },
                {"refdes": "C1", "label": "CAP", "pins": [{"name": "1"}]},
            ],
            "nets": [{"name": "SIG"}],
            "connections": [
                {"net": "SIG", "refdes": "U1", "pin": "1"},
                {"net": "SIG", "refdes": "C1", "pin": "1"},
            ],
        },
    )
    r = web_client.get("/pcb/web_sheets")
    assert r.status_code == 200
    assert 'data-sheet="hdr"' in r.text
    assert "placement group &#39;hdr&#39; — R1, U1" in r.text
    assert "the whole design — ungrouped parts C1 plus cross-sheet nets" in r.text

    # every part grouped: the overview names the groups, not parts
    handler.put(
        id="web_sheets_full",
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "MCU",
                    "pins": [{"name": "1"}],
                    "group": "core",
                },
            ],
            "nets": [{"name": "SIG"}],
            "connections": [{"net": "SIG", "refdes": "U1", "pin": "1"}],
        },
    )
    r = web_client.get("/pcb/web_sheets_full")
    assert r.status_code == 200
    assert "placement group &#39;core&#39; — U1" in r.text
    assert "the whole design — every group and the nets that cross sheets" in r.text


def test_schematic_draws_the_declared_pad_number(web_client, handler) -> None:
    """gr520803: a pin declared with a ``pad`` binding draws that number
    above the stub — the physical pad a layout reader looks for, which
    the pin NAME never carries ('VSS' on pad 7)."""
    handler.put(
        id="web_pinno",
        args={
            "components": [
                {
                    "refdes": "U2",
                    "label": "PMIC",
                    "pins": [{"name": "VSS", "pad": "7"}, {"name": "1"}],
                },
            ],
            "nets": [{"name": "GND", "class": "ground"}],
            "connections": [{"net": "GND", "refdes": "U2", "pin": "VSS"}],
        },
    )
    r = web_client.get("/pcb/web_pinno/schematic.svg")
    assert r.status_code == 200
    assert 'class="pinno">7</text>' in r.text


def test_schematic_only_drops_non_focus_parts_and_pins(web_client, handler) -> None:
    """gr520807: ``?only=1`` with a live focus removes the dimmed parts
    and the kept parts' off-focus pins outright; without it the same
    focus only dims. The 'only connected' button rides this query."""
    handler.put(
        id="web_only",
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "MCU",
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
                {
                    "refdes": "R1",
                    "label": "RES",
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
                {
                    "refdes": "C1",
                    "label": "CAP",
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
            ],
            "nets": [{"name": "GND", "class": "ground"}, {"name": "SIG"}],
            "connections": [
                {"net": "SIG", "refdes": "U1", "pin": "1"},
                {"net": "SIG", "refdes": "R1", "pin": "1"},
                {"net": "GND", "refdes": "U1", "pin": "2"},
                {"net": "GND", "refdes": "C1", "pin": "1"},
            ],
        },
    )
    dim = web_client.get("/pcb/web_only/schematic.svg?focus=U1").text
    assert '<g class="sch-part dimmed" data-handle="C1"' in dim

    only = web_client.get("/pcb/web_only/schematic.svg?focus=U1&only=1").text
    assert 'data-handle="C1"' not in only
    assert "sch-part dimmed" not in only
    assert 'data-handle="U1.2"' in only  # the focus part keeps every pin
    assert 'data-handle="R1.1"' in only
    assert 'data-handle="R1.2"' not in only  # off-focus pins drop too
    assert "connected only" in only

    net = web_client.get("/pcb/web_only/schematic.svg?focus=net:SIG&only=1").text
    assert 'data-handle="U1.1"' in net
    assert 'data-handle="U1.2"' not in net


def _view_token(page_edit, slug):
    page = page_edit(slug)
    return capture_page(page).token


def test_board_svg_flip_renders_the_bottom_view(web_client, handler, page_edit) -> None:
    """``board.svg?flip=1`` is the mirrored bottom view (gerber_view's
    ``_FLIPPED_STACK``): B.* layers paint on top, ``data-side`` marks it."""

    _seed(handler)
    token = _view_token(page_edit, "web_pcb")
    top = web_client.get("/pcb/web_pcb/board.svg", params={"shown": token})
    bottom = web_client.get(
        "/pcb/web_pcb/board.svg", params={"shown": token, "flip": "1"}
    )
    assert top.status_code == 200 and bottom.status_code == 200
    assert 'data-side="bottom"' in bottom.text
    assert "data-side" not in top.text
    assert bottom.text.index('id="layer-B_Cu"') > bottom.text.index('id="layer-F_Cu"')


def test_board_svg_caches_on_the_shown_token(
    web_client, handler, page_edit, monkeypatch
) -> None:
    """gr518348 — the fab render (model + gerber export + reparse) is
    cached on the shown snapshot token: a reload of an unchanged board
    is a hit, flip is a separate entry, and a board change mints a new
    token so nothing stale is ever served."""
    from precis_pcb.handler import PcbHandler
    from precis_pcb.web import routes as pcb_routes

    pcb_routes._FAB_SVG_CACHE.clear()
    _seed(handler)
    assert 'id="pcb-board-loading"' in web_client.get("/pcb/web_pcb").text
    token = _view_token(page_edit, "web_pcb")

    calls: list[int] = []
    real = PcbHandler._render_fab_svg

    def counting(self, *args, **kwargs):
        calls.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PcbHandler, "_render_fab_svg", counting)

    top = web_client.get("/pcb/web_pcb/board.svg", params={"shown": token})
    again = web_client.get("/pcb/web_pcb/board.svg", params={"shown": token})
    assert top.status_code == 200 and again.status_code == 200
    assert again.text == top.text and len(calls) == 1

    bottom = web_client.get(
        "/pcb/web_pcb/board.svg", params={"shown": token, "flip": "1"}
    )
    assert bottom.status_code == 200 and len(calls) == 2
    again2 = web_client.get("/pcb/web_pcb/board.svg", params={"shown": token})
    assert again2.text == top.text and len(calls) == 2

    # a board change mints a new token: the stale one 409s before any
    # render, the new one renders fresh
    assert (
        web_client.post(
            "/pcb/web_pcb/pin", data={"refdes": "U1", "pinned": "1"}
        ).status_code
        == 200
    )
    token2 = _view_token(page_edit, "web_pcb")
    assert token2 != token
    assert (
        web_client.get("/pcb/web_pcb/board.svg", params={"shown": token}).status_code
        == 409
    )
    pinned = web_client.get("/pcb/web_pcb/board.svg", params={"shown": token2})
    assert pinned.status_code == 200 and len(calls) == 3
    pcb_routes._FAB_SVG_CACHE.clear()


def test_detail_title_uses_the_captured_read_transaction(
    web_client, handler, monkeypatch
) -> None:
    from precis_pcb.web import routes as pcb

    slug = "web_title_snapshot"
    _seed(handler, slug=slug)
    open_page = pcb.PageEdit.open

    def change_title_before_capture(host, records, slug):
        with edit_design(host, slug) as saved:
            saved.title = "Title committed before the view snapshot"
        page = open_page(host, records, slug)
        with edit_design(host, slug) as saved:
            saved.title = "Title committed after the view snapshot"
        return page

    monkeypatch.setattr(pcb.PageEdit, "open", change_title_before_capture)
    response = web_client.get(f"/pcb/{slug}")
    assert response.status_code == 200
    assert "Title committed before the view snapshot" in response.text
    assert "Title committed after the view snapshot" not in response.text


def test_schematic_renders_before_any_placement(web_client, handler) -> None:
    _seed(handler, slug="web_schem")
    r = web_client.get("/pcb/web_schem/schematic.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert ">U1</text>" in r.text
    assert ">SIG</text>" in r.text  # signal net label
    assert ">GND</text>" not in r.text  # ground draws as the glyph


def test_schematic_handles_resolve_through_the_argue_parser(
    web_client, handler, page_edit
) -> None:
    """Cross-probing (workbench spec): every data-handle the schematic
    stamps is argue grammar — a part, a pin or a net — and resolves
    against the SAME live board the board SVG's handles do."""
    import re

    from precis_pcb import argue

    _seed(handler)
    page = page_edit("web_pcb")
    svg = web_client.get("/pcb/web_pcb/schematic.svg").text
    handles = re.findall(r'data-handle="([^"]+)"', svg)
    # part, pin, net — and the power/ground exception's net-class stamp
    assert {"U1", "R1"} <= set(handles)
    assert "U1.1" in handles
    assert "net:SIG" in handles and "net:GND" in handles
    assert 'data-net-class="ground"' in svg
    resolved, unknown = argue.resolve(page, page.ref_id, handles)
    assert unknown == []
    assert {r.kind for r in resolved} == {"part", "pin", "net"}
    # the pin and the part are the same object the board resolves
    kinds = {r.handle: r.kind for r in resolved}
    assert kinds["U1"] == "part" and kinds["U1.1"] == "pin"
    assert kinds["net:SIG"] == "net"


def test_selection_panel_lays_out_info_and_preview(web_client, handler) -> None:
    """gr520538: the selection info and the part preview are two boxes in
    one flex row (side by side when wide, stacked when narrow); the
    preview element waits for pcb-selection.js to point it at the part's
    cached JLCPCB thumbnail."""
    _seed(handler)
    r = web_client.get("/pcb/web_pcb")
    assert r.status_code == 200
    for marker in (
        'id="pcb-selection-layout"',
        'id="pcb-selection-preview"',
        'id="pcb-selection-thumb"',
        "#pcb-selection-layout { display: flex; flex-wrap: wrap",
    ):
        assert marker in r.text, marker
    # the thumbnail is driven from the cached part route, never a hotlink
    sel_js = (PCB_STATIC / "pcb-selection.js").read_text(encoding="utf-8")
    assert "/part/" in sel_js and "/thumb" in sel_js
    assert "showPreview(o)" in sel_js and "showPreview(null)" in sel_js


def test_selection_controls_are_styled_titled_and_disabled(web_client, handler) -> None:
    """gr520539: the four selection controls read as buttons — styled,
    each carrying a hover tooltip saying what it does, and disabled when
    it cannot apply (Deselect included: nothing selected, nothing to
    clear)."""
    _seed(handler)
    r = web_client.get("/pcb/web_pcb")
    assert r.status_code == 200
    for bid in (
        "pcb-copy-selection",
        "pcb-select-component",
        "pcb-select-net",
        "pcb-deselect",
    ):
        i = r.text.index(f'id="{bid}"')
        tag = r.text[r.text.rindex("<button", 0, i) : r.text.index(">", i)]
        assert "disabled" in tag, bid
        assert 'title="' in tag, bid
        assert "rounded border border-line" in tag, bid
        assert "disabled:opacity-50" in tag, bid
    sel_js = (PCB_STATIC / "pcb-selection.js").read_text(encoding="utf-8")
    # Deselect's enabled state is wired like the other controls'
    assert "deselect.disabled = true" in sel_js
    assert "deselect.disabled = false" in sel_js


def test_granularity_toggle_switches_part_and_detail_selection(
    web_client, handler
) -> None:
    """gr520543: the layout toolbar carries a two-mode selection
    granularity toggle — 'detail' keeps the top-kind pick (pad, outline
    or track segment), 'part' resolves the click to the whole part (a
    track to its net). Remembered per user like the other toggles."""
    _seed(handler)
    r = web_client.get("/pcb/web_pcb")
    assert r.status_code == 200
    i = r.text.index('id="pcb-granularity"')
    tag = r.text[r.text.rindex("<button", 0, i) : r.text.index(">", i)]
    assert 'title="' in tag and "select: detail" in r.text[i:]
    sel_js = (PCB_STATIC / "pcb-selection.js").read_text(encoding="utf-8")
    assert "granularity() === 'part'" in sel_js
    assert "instance:${o.instance_id}" in sel_js  # pad/part → whole part
    assert "net:${o.net_id}" in sel_js  # a track resolves to its net
    assert "precis:pcb-workbench:granularity" in sel_js


def test_selection_nav_links_related_objects(web_client, handler) -> None:
    """gr520544: a selection is not a dead end — the panel carries a nav
    line and pcb-selection.js links pad→part+net, via/track→net,
    net→its pads and part→its pads and nets (click re-selects)."""
    _seed(handler)
    r = web_client.get("/pcb/web_pcb")
    assert r.status_code == 200
    assert 'id="pcb-selection-nav"' in r.text
    sel_js = (PCB_STATIC / "pcb-selection.js").read_text(encoding="utf-8")
    assert "showNav(o)" in sel_js and "showNav(null)" in sel_js
    assert "padsOf" in sel_js and "navLink" in sel_js
    assert "`instance:${o.instance_id}`" in sel_js
    assert "`net:${o.net_id}`" in sel_js


def test_part_thumbnail_via_safe_get_cached_on_ref(records, page_edit) -> None:
    """The thumbnail resolves through the fetch seam (production: safe_get)
    once, caches b64+mime on the part ref's meta, and never refetches."""
    from precis_pcb.web import pcb_parts

    ref_id = records.ensure_part_ref("C99999", uncatalogued_ok=True)
    page = page_edit("thumbnail")
    calls = []

    def fake_fetch(lcsc):
        calls.append(lcsc)
        return (b"\x89PNGx", "image/png")

    assert pcb_parts.thumbnail(page, "C99999", fetch=fake_fetch) == (
        b"\x89PNGx",
        "image/png",
    )
    # second ask reads the meta cache — no fetch
    assert pcb_parts.thumbnail(page, "C99999", fetch=fake_fetch) == (
        b"\x89PNGx",
        "image/png",
    )
    assert calls == ["C99999"]
    assert records.get_ref(kind="part", id=ref_id).meta["thumb"]["mime"] == "image/png"
    # the production fetch's two hops go through the SSRF guard
    src = __import__("pathlib").Path(pcb_parts.__file__).read_text(encoding="utf-8")
    assert "safe_get(" in src


def test_part_thumbnail_refuses_a_non_raster_upstream(records, page_edit) -> None:
    """An upstream ``image/svg+xml`` (or any non-allowlisted type) is a
    miss, and so is a poisoned cache entry — a same-origin SVG thumb
    would execute script on a direct navigation."""
    from precis_pcb.web import pcb_parts

    ref_id = records.ensure_part_ref("C88888", uncatalogued_ok=True)
    page = page_edit("thumbnail")
    fetched = pcb_parts.thumbnail(
        page, "C88888", fetch=lambda lcsc: (b"<svg/>", "image/svg+xml")
    )
    assert fetched is None
    assert records.get_ref(kind="part", id=ref_id).meta["thumb"] == {"miss": True}
    # a cached non-raster mime is refused too (pre-allowlist entries)
    ref2_id = records.ensure_part_ref("C77777", uncatalogued_ok=True)
    import base64 as _b64

    thumb = {"mime": "image/svg+xml", "b64": _b64.b64encode(b"<svg/>").decode()}
    records.update_ref(ref2_id, meta_patch={"thumb": thumb})
    assert pcb_parts.thumbnail(page, "C77777") is None
    # the served response sniffs nothing
    routes_src = (pathlib.Path(pcb_parts.__file__).with_name("routes.py")).read_text(
        encoding="utf-8"
    )
    assert '"X-Content-Type-Options": "nosniff"' in routes_src


def test_board_endpoint_renders_even_before_placement(web_client, handler) -> None:
    """The fab renderer degrades gracefully on an unplaced design (empty
    films, not an error) — the endpoint serves whatever it produces."""
    _seed(handler, slug="web_bare")
    r = web_client.get("/pcb/web_bare/board.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")


def test_board_endpoint_422_when_render_raises(
    web_client, handler, monkeypatch
) -> None:
    """A render failure answers with the 422 explanation, never a 500."""
    _seed(handler, slug="web_boom")

    def boom(self, *args, **kw):
        raise RuntimeError("films exploded")

    monkeypatch.setattr("precis_pcb.handler.PcbHandler._render_view", boom)
    r = web_client.get("/pcb/web_boom/board.svg")
    assert r.status_code == 422
    assert "place + route" in r.text


# ── argue with the design: POST /pcb/{slug}/note
#    (docs/backlog/pcb-argue-with-design.md slice 1) ────────────────────────


def _fake_router(monkeypatch, answer: str = "Move R1 next to U1.") -> list:
    """Stub the LLM router at the seam ``precis_pcb.argue.ask`` calls
    (``route``), recording every request it saw."""
    import precis.utils.llm.router as router

    seen: list = []

    def fake_route(req):
        seen.append(req)
        return router.LlmResult(
            text=answer, cost_usd=0.01, turns_used=1, model="m", tier=req.tier
        )

    monkeypatch.setattr(router, "route", fake_route)
    return seen


def test_note_resolves_clicked_handles_stores_verbatim_and_answers(
    web_client, handler, design, host
) -> None:
    _seed(handler, slug="web_argue")
    seen = host.models.requests
    host.models.answers.append(SimpleNamespace(text="Move R1 next to U1.", error=None))
    text = "  U1.1 should not share net:SIG with R1 — move R1 closer.\n"
    r = web_client.post(
        "/pcb/web_argue/note",
        json={"text": text, "handles": ["U1.1", "net:SIG", "R1"]},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] and not data["degraded"]
    assert data["about"] == ["U1.1", "net:SIG", "R1"]
    notes = design("web_argue").notes
    assert [n["kind"] for n in notes] == ["question", "answer"]
    q, a = notes
    assert q["body"] == text  # byte-identical, not stripped or rewritten
    assert q["about"] == ["U1.1", "net:SIG", "R1"]
    assert q["origin"] == "user"
    assert a["re"] == q["name"] and a["origin"] == "proposed"
    assert a["body"] == "Move R1 next to U1."
    assert a["about"] == q["about"]
    # The model saw the resolved context for each handle, not just names.
    assert len(seen) == 1
    prompt = seen[0]["prompt"]
    assert "- U1.1 (pin):" in prompt and "'net': 'SIG'" in prompt
    assert "- net:SIG (net):" in prompt and "'refdes': 'R1'" in prompt
    assert "- R1 (part):" in prompt and "RES-0402-10k" in prompt
    assert seen[0]["source"] == "pcb-argue"
    # The response carries the re-rendered ledger with both notes.
    assert 'data-count="2"' in data["html"]
    assert "Move R1 next to U1." in data["html"]


def test_note_rejects_an_unknown_handle_with_the_valid_roster(
    web_client, handler, design, host
) -> None:
    _seed(handler, slug="web_argue_bad")
    seen = host.models.requests
    r = web_client.post(
        "/pcb/web_argue_bad/note",
        json={"text": "U7.2 looks shorted", "handles": ["U7.2", "U1"]},
    )
    assert r.status_code == 400
    data = r.json()
    assert data["unknown"] == ["U7.2"]
    assert "U7.2" in data["error"]
    assert data["valid"]["parts"] == ["R1", "U1"]
    assert "U1.3" in data["valid"]["pins"] and "R1.2" in data["valid"]["pins"]
    assert data["valid"]["nets"] == ["net:GND", "net:SIG"]
    assert design("web_argue_bad").notes == []  # nothing stored
    assert seen == []  # and the model was never asked


def test_whole_design_argument_needs_no_handle_and_typed_handles_count(
    web_client, handler, design, host
) -> None:
    _seed(handler, slug="web_argue_whole")
    host.models.answers.extend([SimpleNamespace(text="Agreed.", error=None)] * 2)
    r = web_client.post(
        "/pcb/web_argue_whole/note", json={"text": "the whole board is too dense"}
    )
    assert r.status_code == 200, r.text
    q = next(
        n for n in design("web_argue_whole").notes if n["name"] == r.json()["name"]
    )
    assert q["about"] == []  # "the" is prose, not a handle
    # A handle typed by hand (no click) resolves and lands in about too.
    r = web_client.post(
        "/pcb/web_argue_whole/note", json={"text": "and R1.2 is floating"}
    )
    assert r.status_code == 200
    q = next(
        n for n in design("web_argue_whole").notes if n["name"] == r.json()["name"]
    )
    assert q["about"] == ["R1.2"]


def test_note_degrades_to_recorded_unanswered_when_the_model_fails(
    web_client, handler, design, host
) -> None:
    _seed(handler, slug="web_argue_down")

    host.models.answers.append(SimpleNamespace(text="", error="router offline"))
    r = web_client.post("/pcb/web_argue_down/note", json={"text": "U1 is upside down"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["degraded"] is True and data["answer"] is None
    assert "router offline" in data["detail"]
    notes = design("web_argue_down").notes
    assert len(notes) == 1 and notes[0]["kind"] == "question"
    assert notes[0]["about"] == ["U1"]


def test_note_route_404_and_400_shapes(web_client, handler) -> None:
    assert web_client.post("/pcb/nope/note", json={"text": "x"}).status_code == 404
    _seed(handler, slug="web_argue_shapes")
    assert (
        web_client.post("/pcb/web_argue_shapes/note", json={"text": "  "}).status_code
        == 400
    )
    assert (
        web_client.post(
            "/pcb/web_argue_shapes/note", json={"text": "x", "handles": "U1"}
        ).status_code
        == 400
    )
    r = web_client.post(
        "/pcb/web_argue_shapes/note",
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 400


def test_detail_page_has_the_text_box_no_place_or_route_button_and_the_notes(
    web_client, handler, host
) -> None:
    _seed(handler, slug="web_argue_page")
    host.models.answers.append(SimpleNamespace(text="Swap them.", error=None))
    web_client.post(
        "/pcb/web_argue_page/note",
        json={"text": "R1 and U1 are swapped", "handles": ["R1", "U1"]},
    )
    # A part retired after the argument reads as a dangling anchor, not an
    # error — on the page and in view='notes'.
    with edit_design(host, "web_argue_page") as saved:
        for key in ("components", "connections"):
            saved.board[key] = [
                row for row in saved.board[key] if row["refdes"] != "R1"
            ]
    r = web_client.get("/pcb/web_argue_page")
    assert r.status_code == 200
    assert 'id="pcb-argue-text"' in r.text
    assert "/pcb/web_argue_page/note" in r.text
    assert "pcb-argue.js" in r.text
    assert "R1 and U1 are swapped" in r.text and "Swap them." in r.text
    assert "dangling: no longer on the board" in r.text
    lowered = r.text.lower()
    for forbidden in (">place<", ">route<", "place board", "route board"):
        assert forbidden not in lowered

    body = handler.get(id="web_argue_page", view="notes").body
    assert "# notes — 2" in body
    assert "about: R1 U1" in body
    assert "dangling (no longer on the board): R1" in body
    assert "R1 and U1 are swapped" in body and "Swap them." in body
    assert " · answer · proposed · " in body


@pytest.mark.parametrize(
    "path", ["/pcb/fixture/chat", "/pcb/fixture/chat/apply", "/pcb/import"]
)
def test_pcb_post_auth_and_cross_origin_refused_before_handler(
    secured_web_client, records, path, monkeypatch
):
    # No user/model/board writer is involved: the shared middleware owns refusal.
    assert (
        secured_web_client.post(
            path, headers={"Origin": "https://foreign.example"}, data={}
        ).status_code
        == 403
    )
    # The fresh fixture has no enabled roster: this is intentionally503.
    assert secured_web_client.post(path, data={}).status_code == 503
    monkeypatch.setattr(records, "count_web_users", lambda **_: 1)
    assert secured_web_client.post(path, data={}).status_code == 401


# ── GET /pcb/{slug}/export.epro2 (gr495289, Reto's ruling 1a) ────────────

_EPRO_PADS = {
    "pads": [
        {"number": n, "shape": "RECT", "x": x, "y": 0.0, "w": 0.4, "h": 0.4}
        for n, x in (("1", -0.5), ("2", 0.5))
    ],
    "pin_map": {"1": {"name": "1", "tags": []}, "2": {"name": "2", "tags": []}},
}


def _seed_placed(handler, slug: str) -> None:
    handler.put(
        id=slug,
        args={
            "components": [
                {
                    "refdes": f"R{k}",
                    "label": "10k",
                    "part": "C25744",
                    "x": 5.0 + 6.0 * k,
                    "y": 8.0,
                    "pins": [{"name": "1"}, {"name": "2"}],
                }
                for k in (1, 2)
            ],
            "nets": [{"name": "SIG"}, {"name": "GND", "class": "ground"}],
            "connections": [
                {"net": "SIG", "refdes": "R1", "pin": "1"},
                {"net": "SIG", "refdes": "R2", "pin": "1"},
                {"net": "GND", "refdes": "R1", "pin": "2"},
                {"net": "GND", "refdes": "R2", "pin": "2"},
            ],
            "features": [
                {
                    "ftype": "outline",
                    "geom": {"path": [[0, 0], [24, 0], [24, 16], [0, 16]]},
                }
            ],
        },
    )
    handler.host.catalog.put_footprint("C25744", _EPRO_PADS)


def test_epro_download_is_the_mcp_views_bytes(web_client, handler, tmp_path) -> None:
    import hashlib

    _seed_placed(handler, "web_epro")
    body = handler.get(id="web_epro", view="epro", args={"dir": str(tmp_path)}).body
    path = next(
        line.split(": ", 1)[1]
        for line in body.splitlines()
        if line.startswith("download")
    )
    r = web_client.get(path)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == 'attachment; filename="web_epro.epro2"'
    assert f"sha256: {hashlib.sha256(r.content).hexdigest()}" in body
    # the same bytes without the sha guard, and the board page links it
    assert web_client.get("/pcb/web_epro/export.epro2").content == r.content
    assert "/pcb/web_epro/export.epro2" in web_client.get("/pcb/web_epro").text


def test_epro_download_refuses_a_link_to_an_edited_board(web_client, handler) -> None:
    _seed_placed(handler, "web_epro_edit")
    target, ref = handler._read_target("web_epro_edit")
    before = target.epro_build(ref.id)
    assert before is not None
    assert web_client.get(before.download_path()).status_code == 200
    # locking a part changes the COMPONENT record, so the bytes change
    handler.put(
        id="web_epro_edit", args={"op": "move", "refdes": "R1", "fixed": "both"}
    )
    target, ref = handler._read_target("web_epro_edit")
    after = target.epro_build(ref.id)
    assert after is not None and after.sha256 != before.sha256
    assert web_client.get(before.download_path()).status_code == 409
    assert web_client.get(after.download_path()).status_code == 200


def test_epro_download_refuses_a_stale_sha(web_client, handler) -> None:
    _seed_placed(handler, "web_epro_stale")
    stale = "0" * 16
    r = web_client.get(f"/pcb/web_epro_stale/export.epro2?sha={stale}")
    assert r.status_code == 409
    assert "run view='epro' again" in r.text
    assert stale not in r.text  # caller text is not echoed
    assert r.headers["content-type"].startswith("text/plain")


def test_epro_download_404(web_client) -> None:
    assert web_client.get("/pcb/nope/export.epro2").status_code == 404


# ── GET /pcb/{slug}/fab.zip + the export toolbar (gr496699) ─────────────


def test_fab_zip_downloads_the_full_production_package(web_client, handler) -> None:
    import io
    import zipfile

    _seed_placed(handler, "web_fab")
    r = web_client.get("/pcb/web_fab/fab.zip")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == (
        'attachment; filename="web_fab-fab-package.zip"'
    )
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(zf.namelist()) == [
        "web_fab-bom.csv",
        "web_fab-cpl.csv",
        "web_fab-fab.zip",
    ]
    # the nested zip is the same gerber+drill bundle view='fab' writes
    inner = zipfile.ZipFile(io.BytesIO(zf.read("web_fab-fab.zip")))
    names = inner.namelist()
    assert "web_fab-Edge_Cuts.gbr" in names
    assert "web_fab-F_Cu.gbr" in names
    bom = zf.read("web_fab-bom.csv").decode(encoding="utf-8")
    assert "R1" in bom and "C25744" in bom
    assert "R1" in zf.read("web_fab-cpl.csv").decode(encoding="utf-8")


def test_detail_export_toolbar_links_both_downloads(web_client, handler) -> None:
    _seed_placed(handler, "web_toolbar")
    r = web_client.get("/pcb/web_toolbar")
    assert r.status_code == 200
    assert 'href="/pcb/web_toolbar/fab.zip"' in r.text
    assert 'href="/pcb/web_toolbar/export.epro2"' in r.text
    assert 'href="/pcb/new"' in r.text
    assert "production files" in r.text


# ── GET /pcb/new + POST /pcb/import (gr496699 slice 2) ──────────────────

_EPRO_TINY = pathlib.Path(__file__).parent.parent / "fixtures" / "pcb_epro_tiny"


def _epro2_bytes(*, lone_pin_net: bool = False) -> bytes:
    """The tiny fixture board as a real ``.epro2`` upload (the same zip
    ``test_pcb_epro_import.py`` feeds the importer)."""
    import io
    import zipfile

    board = (_EPRO_TINY / "board.epru").read_bytes()
    if lone_pin_net:
        stream = board.decode(encoding="utf-8")
        stream = stream.replace(
            '"id":"s2p3m"}||{"parentId":"s2p3","key":"Pin Name",'
            '"value":"GND","partId":"U.1"',
            '"id":"s2p3m"}||{"parentId":"s2p3","key":"Pin Name",'
            '"value":"LONE_PIN","partId":"U.1"',
        )
        stream = stream.replace(
            '{"type":"DOCHEAD","ticket":70}||{"docType":"FOOTPRINT"',
            '{"type":"NET","ticket":15,"id":"[\\"NET\\",\\"LONE\\"]"}||'
            '{"netType":null}|\n'
            '{"type":"PAD_NET","ticket":98,"id":"[\\"PAD_NET\\",\\"c2\\",'
            '\\"3\\",\\"f3\\"]"}||{"padNet":"LONE","padLen":null,"attrsMap":{}}|\n'
            '{"type":"DOCHEAD","ticket":70}||{"docType":"FOOTPRINT"',
        )
        board = stream.encode(encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("project2.json", (_EPRO_TINY / "project2.json").read_bytes())
        zf.writestr("board.epru", board)
    return buf.getvalue()


def test_import_upload_creates_the_board_and_shows_the_report(
    web_client, design
) -> None:
    r = web_client.post(
        "/pcb/import",
        files={
            "file": ("tiny.epro2", _epro2_bytes(lone_pin_net=True), "application/zip")
        },
    )
    assert r.status_code == 200, r.text
    assert design("tiny").slug == "tiny"
    assert "Imported tiny" in r.text
    assert "component(s)" in r.text
    assert "applied:" in r.text
    assert "stackup:" in r.text
    assert "net(s) with fewer than 2 pins" in r.text
    assert "LONE" in r.text
    assert "marked unused" in r.text
    assert "U1.LONE_PIN" in r.text
    assert 'href="/pcb/tiny"' in r.text
    # the imported board's own page then serves it
    assert web_client.get("/pcb/tiny").status_code == 200


def test_import_taken_slug_is_refused(web_client, handler) -> None:
    _seed_placed(handler, "web-taken")
    r = web_client.post(
        "/pcb/import",
        files={"file": ("other.epro2", _epro2_bytes(), "application/zip")},
        data={"slug": "web-taken"},
    )
    assert r.status_code == 400
    assert "already exists" in r.text or "fresh slug" in r.text


def test_import_refuses_a_zip_that_is_not_an_epro2(web_client) -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("README.txt", "not a board")
    r = web_client.post(
        "/pcb/import",
        files={"file": ("not-board.epro2", buf.getvalue(), "application/zip")},
    )
    assert r.status_code == 400
    assert "project2.json" in r.text
    assert "EasyEDA Pro" in r.text


def test_import_refuses_slug_new(web_client) -> None:
    r = web_client.post(
        "/pcb/import",
        files={"file": ("tiny.epro2", _epro2_bytes(), "application/zip")},
        data={"slug": "new"},
    )
    assert r.status_code == 400
    assert "another slug" in r.text


def test_import_enforces_the_upload_cap(web_client, monkeypatch) -> None:
    from precis_pcb.web import routes as pcb

    monkeypatch.setattr(pcb, "_EPRO_UPLOAD_MAX", 4)
    r = web_client.post(
        "/pcb/import",
        files={"file": ("tiny.epro2", b"PK\x03\x04x", "application/zip")},
    )
    assert r.status_code == 400
    assert "larger than" in r.text
    assert "CLI" in r.text


def test_create_refuses_blank_and_new_slugs(web_client) -> None:
    assert web_client.post("/pcb/create", data={"slug": "  "}).status_code == 400
    r = web_client.post("/pcb/create", data={"slug": "new"})
    assert r.status_code == 400
    assert "another slug" in r.text
