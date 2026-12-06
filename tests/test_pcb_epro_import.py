"""EasyEDA import on the document host and deferred database updates.

Acceptance criterion 2 from the ``pcb-epro-import`` item (shipped; git history): after an
import the instance and connection counts equal the source's, the derived
stackup lands, plane assignments resolve, ``view='drc'`` runs and
``op='route'`` enqueues without refusing. Criterion 3 (a named pin reaches
real copper through ``pin_map``) is pinned on a synthetic footprint in
``test_pcb_footprint_pin_map.py`` and re-checked here on the imported one,
because the synthetic case cannot catch the reader handing over a map the
store then drops.

The pure reader's own output is pinned in ``test_pcb_epro_design.py``;
These tests check what survives import and how the engine uses it.
"""

from __future__ import annotations

import io
import json
import math
import os
import pathlib
import zipfile

import pytest

from precis.errors import BadInput
from precis_pcb import epro, padplace, session
from precis_pcb import ir as pcb_ir
from precis_pcb.design_web import ImportEdit
from precis_pcb.ingest import pcb_epro
from tests.host_fixtures import edit_design

_FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "pcb_epro_tiny"


def _zip(board: bytes | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("project2.json", (_FIXTURE / "project2.json").read_bytes())
        zf.writestr("board.epru", board or (_FIXTURE / "board.epru").read_bytes())
    return buf.getvalue()


@pytest.fixture
def imported(store):
    return pcb_epro.import_epro(store, _zip(), slug="epro-import-1", title="Tiny")


def test_by_default_only_source_locked_parts_are_locked(tiny_import, design) -> None:
    """Reto, 2026-09-30: "only actually freeze when needed" -- an import
    locks what the source locked and nothing else."""
    instances = design(tiny_import.slug).batch()["components"]
    assert any(i.get("fixed") is None for i in instances)
    assert not any("imported LOCKED" in w for w in tiny_import.warnings)


def test_alignment_candidates_are_listed_not_locked() -> None:
    """Reto, 2026-10-02 (pcb-easyeda-round-trip-5): the import lists parts
    that look alignment-critical; it locks none of them."""
    from precis_pcb import epro

    design = epro.Design(
        components=[
            {"refdes": "LED3", "x": 50.0, "y": 30.0, "footprint": "0603"},
            {"refdes": "D7", "x": 40.0, "y": 30.0, "footprint": "LED_0805"},
            {"refdes": "SW1", "x": 60.0, "y": 30.0, "footprint": "TS-1187"},
            {"refdes": "CN1", "x": 12.0, "y": 47.0, "footprint": "STANDOFF"},
            {"refdes": "J2", "x": 98.0, "y": 30.0, "footprint": "USB_C"},
            {"refdes": "J3", "x": 50.0, "y": 30.0, "footprint": "HDR"},
            {"refdes": "R1", "x": 20.0, "y": 20.0, "footprint": "0402"},
            {"refdes": "SW9", "x": 70.0, "y": 30.0, "footprint": "X", "fixed": "both"},
        ],
        features=[
            {
                "ftype": "outline",
                "geom": {"path": [[0, 0], [100, 0], [100, 60], [0, 60]]},
            },
        ],
        footprints=[
            {"name": "STANDOFF", "holes": [{"x": 0.0, "y": 0.0, "dia_mm": 6.4}]},
        ],
    )
    got = dict(pcb_epro.alignment_candidates(design))
    assert set(got) == {"LED3", "D7", "SW1", "CN1", "J2"}
    assert "user-facing" in got["D7"]  # footprint name, not refdes
    assert "own hole" in got["CN1"]
    assert "board edge" in got["J2"]
    assert "J3" not in got and "R1" not in got  # mid-board header, a resistor
    assert "SW9" not in got  # the source already locked it
    assert all(c.get("fixed") in (None, "both") for c in design.components)


def test_edge_connector_uses_the_outline_polygon_not_its_bbox() -> None:
    """An L-shaped board: a connector on the inner edge of the notch is an
    edge connector; one in the notch near the bounding-box corner is not."""
    from precis_pcb import epro

    design = epro.Design(
        components=[
            {"refdes": "J5", "x": 52.0, "y": 45.0, "footprint": "HDR"},
            {"refdes": "J6", "x": 98.0, "y": 58.0, "footprint": "HDR"},
        ],
        features=[
            {
                "ftype": "outline",
                "geom": {
                    "path": [[0, 0], [100, 0], [100, 30], [50, 30], [50, 60], [0, 60]]
                },
            },
        ],
    )
    got = dict(pcb_epro.alignment_candidates(design))
    assert set(got) == {"J5"}
    assert "2.0 mm from the board edge" in got["J5"]


def test_freeze_import_locks_every_part(import_epro, design) -> None:
    result = import_epro(_zip(), slug="epro-import-frozen", title="Tiny", freeze=True)
    instances = design(result.slug).batch()["components"]
    assert instances and all(i["fixed"] == "both" for i in instances)
    assert any("imported LOCKED" in w for w in result.warnings)


# ── the rows arrived ─────────────────────────────────────────────────────
def test_counts_match_the_source(tiny_import, design) -> None:
    """The source's own record counts, not a plausible-looking subset.
    Two COMPONENTs and three live PAD_NET rows -> two instances and three
    connections."""
    assert tiny_import.created is True
    assert tiny_import.stats["components"] == 2
    assert tiny_import.stats["connections"] == 3

    board = design(tiny_import.slug).board
    assert len(board["components"]) == 2
    members = [(m["refdes"], m["pin"]) for m in board["connections"]]
    assert len(members) == 3
    assert set(members) == {("R1", "1"), ("U1", "VDD"), ("U1", "GND")}


def test_imported_holes_reach_the_drill_and_drc_readers(
    tiny_import, handler, design
) -> None:
    """heater-base-test: the importer wrote ``geom: {x, y, dia_mm}``, a
    shape no reader takes, so none of the board's 24 mounting holes
    reached the drill file, DRC or the router, and nothing said so."""
    holes = session.mounting_holes_from_features(
        design(tiny_import.slug).board["features"]
    )
    # Features carry only the board's own hole; R1's footprint hole is
    # derived per instance by the IR, so the drill file/DRC still see both.
    assert sorted(round(h.drill_mm, 3) for h in holes) == [6.0]
    target, ref = handler._read_target(tiny_import.slug)
    ir = target._build_ir(ref.id, target.store.pcb_graph(ref.id))
    assert len(target._drc_drills(ir)) == 2


def test_the_outline_and_the_mounting_hole_land_as_features(
    tiny_import, design
) -> None:
    features = design(tiny_import.slug).board["features"]
    ftypes = [f["ftype"] for f in features]
    assert ftypes.count("outline") == 1
    # Only the board's free-pad hole is a feature; R1's hole lives on its
    # footprint (footprint-local), never as a part-owned absolute feature.
    assert ftypes.count("mounting_hole") == 1
    assert {
        f["geom"].get("part") for f in features if f["ftype"] == "mounting_hole"
    } == {None}
    r0603 = next(
        fp
        for fp in design(tiny_import.slug).board["footprints"]
        if fp["name"] == "R0603"
    )
    assert r0603["holes"] == [pytest.approx({"x": 1.016, "y": -0.508, "dia_mm": 0.508})]

    outline = next(f for f in features if f["ftype"] == "outline")
    xs = [p[0] for p in outline["geom"]["path"]]
    # The board's own 1000 mil width, not a bbox around the two parts.
    assert max(xs) - min(xs) == pytest.approx(1000 * 0.0254, abs=1e-6)

    hole = next(
        f for f in features if f["ftype"] == "mounting_hole" and "part" not in f["geom"]
    )
    assert hole["geom"]["diameter"] == pytest.approx(6.0, abs=1e-5)
    # NOT marked fixed: pcb_features.fixed is unconstrained text that
    # nothing reads, so a value there would claim a freeze that does not
    # exist. Asserted so a later "let's freeze the mechanicals" change
    # has to make the column mean something first.
    assert hole.get("fixed") is None


def test_provenance_is_stamped_on_the_ref(tiny_import, design) -> None:
    """A stored editor version and source hash is what lets a future
    format failure be dated instead of guessed at."""
    prov = design(tiny_import.slug).board["meta"]["epro"]
    assert prov["editor_version"] == "3.2.149"
    assert len(prov["source_sha256"]) == 64
    assert prov["board_uuid"] == "tiny0000000000pcb"
    assert prov["reader_version"] == 1


# ── the stackup + planes ─────────────────────────────────────────────────
def test_the_stackup_comes_from_the_board_not_the_default(tiny_import, design) -> None:
    """``DEFAULT_STACKUP`` names In1.Cu a GND plane; the fixture's inner
    layers are named Inner1/Inner2 in the source and carry no inner pour,
    so a board that kept the default would be claiming a plane the file
    does not have."""
    assert [s["name"] for s in tiny_import.stackup] == [
        "F.Cu",
        "In1.Cu",
        "In2.Cu",
        "B.Cu",
    ]
    board = design(tiny_import.slug).board
    assert [s["name"] for s in board["meta"]["stackup_layers"]] == [
        s["name"] for s in tiny_import.stackup
    ]


def test_a_board_covering_outer_pour_is_pour_carried(
    tiny_import, design, plane_rows
) -> None:
    """The fixture's only POUR is GND over the WHOLE board on B.Cu —
    gr486958: a fill that size is how the source carries the net, not
    local fill. It lands as ``pour_nets`` on the still-signal layer (the
    router keeps routing the other nets around it, so the side is NOT
    lost) and as the same authored ``pcb_planes`` row ``op='plane_net'``
    writes — the row, not the label, is what the router's skip-net
    decision reads."""
    assert tiny_import.planes == {}
    b_cu = next(s for s in tiny_import.stackup if s["name"] == "B.Cu")
    assert b_cu["role"] == "signal"
    assert b_cu["pour_nets"] == ["GND"]
    assert tiny_import.pour_nets == {"B.Cu": ["GND"]}
    assert any("outer layer B.Cu carries a pour" in w for w in tiny_import.warnings)
    assert {(p["layer"], p["net"]) for p in plane_rows(tiny_import.slug)} == {
        ("B.Cu", "GND")
    }
    stored = design(tiny_import.slug).board["meta"]["stackup_layers"]
    assert next(s for s in stored if s["name"] == "B.Cu")["pour_nets"] == ["GND"]


def test_the_router_skips_the_pour_carried_net(
    tiny_import, handler, plane_rows
) -> None:
    """The route job's skip-net decision is ``net_plane_layers != 0``,
    set by re-applying ``pcb_planes`` rows onto the fresh IR — the loop
    below is what both ``pcb_route`` and ``pcb_place`` run verbatim. The
    import's B.Cu/GND row therefore skips GND as a trace and re-pours it
    as fill, exactly like the taz15-blank hand edit it replaces."""
    target, ref = handler._read_target(tiny_import.slug)
    ir = target._build_ir(ref.id, target.store.pcb_graph(ref.id))
    net_id = {str(ir.net_name[n]): n for n in range(ir.n_nets)}
    layer_idx = {str(e.get("name")): i for i, e in enumerate(ir.stackup)}
    for plane in plane_rows(tiny_import.slug):
        ir.promote_plane(net_id[plane["net"]], layer_idx[plane["layer"]])
    gnd = net_id["GND"]
    assert pcb_ir.plane_layers_of(int(ir.net_plane_layers[gnd])) == [layer_idx["B.Cu"]]


def test_a_small_outer_pour_changes_nothing(import_epro, plane_rows) -> None:
    """A pour covering a few percent of the outline is local fill —
    ``pour_nets`` is append-only-by-coverage so a pour-free shape keeps
    its exact pre-key entry (and its content-hash digest)."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    small = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2,"name":"POUR1","order":0,'
        '"path":[["R",0,500,1000,500,0,0]]',
        '"netName":"GND","layerId":2,"width":0.2,"name":"POUR1","order":0,'
        '"path":[["R",400,400,120,120,0,0]]',
    )
    assert small != stream
    result = import_epro(_zip(small.encode("utf-8")), slug="epro-small-pour")
    assert result.planes == {} and result.pour_nets == {}
    b_cu = next(s for s in result.stackup if s["name"] == "B.Cu")
    assert "pour_nets" not in b_cu
    assert plane_rows(result.slug) == []
    assert any("local fill" in w for w in result.warnings)


# ── the design-rule table ────────────────────────────────────────────────
def _rules_stream() -> bytes:
    """The tiny fixture + a two-group rule table (mils, per Pro's own
    units): a DEFAULT group and one NORMAL group, plus a global OTHER
    that must not become a class."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    rules = "".join(
        [
            _RULE
            % (
                "SAFE",
                "Default",
                '{"ruleState":"DEFAULT","ruleContext":{"unit":"mm","safeSpacing":[{"layerId":1,"content":[[4],[6,6],[6,6,6],[6,6,6,6],[6,6,6,6,6],[6,6,6,6,6,6],[6,6,6,6,6,6,6],[10,10,10,10,10,10,10,10],[11.8,6,6,6,6,6,6,6,10,0],[6,6,6,6,6,6,6,10,11.8,6],[6,6,6,6,6,6,6,10,6,6,6],[12,12,12,12,12,12,12,12,12,12,12,12],[14,14,14,14,14,14,14,14,14,14,14,14,14]]}]}}',
            ),
            _RULE
            % (
                "TRACK",
                "Default",
                '{"ruleState":"DEFAULT","ruleContext":{"unit":"mm","track":{"isOpen":true,"content":[{"layerId":1,"stroMin":8,"stroDef":11.811,"stroMax":1000}]}}}',
            ),
            _RULE
            % (
                "RADIUS",
                "Default",
                '{"ruleState":"DEFAULT","ruleContext":{"unit":"mm","defRadius":11.811,"defInner":5.9055}}',
            ),
            _RULE
            % (
                "TRACK",
                "Wide",
                '{"ruleState":"NORMAL","ruleContext":{"unit":"mm","track":{"isOpen":true,"content":[{"layerId":1,"stroMin":16,"stroDef":20,"stroMax":1000}]}}}',
            ),
            _RULE
            % (
                "OTHER",
                "otherClearance",
                '{"ruleState":"DEFAULT","ruleContext":{"unit":"mm","holeClearance":11.8}}',
            ),
        ]
    )
    stream = stream.replace(
        '{"type":"COMPONENT","ticket":60,"id":"c1"}',
        rules + '{"type":"COMPONENT","ticket":60,"id":"c1"}',
    )
    return _zip(stream.encode("utf-8"))


_RULE = '{"type":"RULE","ticket":49,"id":"[\\"RULE\\",\\"%s\\",\\"%s\\"]"}||%s|\n'


def test_the_rule_table_lands_in_net_classes_and_meta(import_epro, design) -> None:
    result = import_epro(_rules_stream(), slug="epro-rules-1", title="Rules")
    board = design(result.slug).board
    classes = board.get("net_classes") or {}
    assert classes["Default"]["track_width_mm"] == pytest.approx(0.3, abs=1e-4)
    assert classes["Default"]["via_dia_mm"] == pytest.approx(0.6, abs=1e-4)
    assert classes["Wide"]["track_width_mm"] == pytest.approx(0.508, abs=1e-4)
    assert set(classes) == {"Default", "Wide"}  # OTHER is global, not a group
    # no selectors in the table: the DEFAULT class lands on every net
    nets = {n["name"]: n.get("class") for n in board["nets"]}
    assert nets == {
        "SIG": "Default",
        "GND": "Default",
        "CURVE": "Default",
        "TEE": "Default",
    }
    rules = board["meta"]["epro_rules"]
    assert len(rules) == 5
    assert {r["type"] for r in rules} == {"RULE"}
    # the fixture's outer POUR outline rides meta.epro_pours for re-export
    pours = board["meta"]["epro_pours"]
    assert len(pours) == 1 and pours[0]["net"] == "GND"
    assert pours[0]["layer"] == "B.Cu" and len(pours[0]["polygon"]) >= 3


def _forget_rules(store, ref_id: int, *, keep: dict[str, str] | None = None) -> None:
    """Make an import look like one from before 8e4e7b614 (gr488912: taz15
    and taz15-blank): no meta rule passthrough, no class on any net —
    except the ``keep`` ``{net: class}`` set here by hand."""
    with store.pool.connection() as conn:
        conn.execute(
            "UPDATE refs SET meta = meta - 'epro_rules' - 'epro_board' "
            "- 'epro_pours' WHERE ref_id = %s",
            (ref_id,),
        )
        conn.execute(
            "UPDATE pcb_nets SET net_class = NULL WHERE ref_id = %s", (ref_id,)
        )
        for net, cls in (keep or {}).items():
            conn.execute(
                "UPDATE pcb_nets SET net_class = %s WHERE ref_id = %s AND name = %s",
                (cls, ref_id, net),
            )
        conn.commit()


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_brings_the_rule_table_to_an_import_that_predates_it(store) -> None:
    """gr488912: a re-import with --update keeps the ref id and gives the
    old import the table — meta passthrough, classes, and each unclassed
    net's class (without the last, the classes bind nothing)."""
    first = pcb_epro.import_epro(store, _rules_stream(), slug="epro-rules-up")
    _forget_rules(store, first.ref_id)
    result = pcb_epro.import_epro(
        store, _rules_stream(), slug="epro-rules-up", update=True
    )
    assert result.ref_id == first.ref_id
    plan = result.update
    assert plan is not None
    assert sorted(plan.classed) == ["CURVE", "GND", "SIG", "TEE"]
    assert "  classed 4 unclassed net(s) from the source's rule table" in plan.lines()
    graph = store.pcb_graph(first.ref_id)
    assert {n["name"]: n["net_class"] for n in graph["nets"]} == dict.fromkeys(
        ["SIG", "GND", "CURVE", "TEE"], "Default"
    )
    assert set(graph["net_classes"]) == {"Default", "Wide"}
    meta = store.get_ref(kind="pcb", id="epro-rules-up").meta or {}
    assert len(meta["epro_rules"]) == 5
    assert meta["epro_pours"]


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_keeps_a_net_class_set_on_the_board(store) -> None:
    first = pcb_epro.import_epro(store, _rules_stream(), slug="epro-rules-kept")
    _forget_rules(store, first.ref_id, keep={"GND": "Wide"})
    result = pcb_epro.import_epro(
        store, _rules_stream(), slug="epro-rules-kept", update=True, dry_run=True
    )
    assert result.update is not None
    assert "GND" not in result.update.classed
    assert result.update.class_differs == ["GND: board Wide, source Default"]
    assert "  net class GND: board Wide, source Default (kept)" in (
        result.update.lines()
    )
    # a dry run writes nothing: SIG is still unclassed
    nets = {n["name"]: n["net_class"] for n in store.pcb_graph(first.ref_id)["nets"]}
    assert nets["SIG"] is None
    pcb_epro.import_epro(store, _rules_stream(), slug="epro-rules-kept", update=True)
    nets = {n["name"]: n["net_class"] for n in store.pcb_graph(first.ref_id)["nets"]}
    assert nets == {
        "GND": "Wide",
        "SIG": "Default",
        "CURVE": "Default",
        "TEE": "Default",
    }


# ── catalog identity + local-vs-catalog footprints (slice 3, Reto 2026-10-14)
_CATALOG_ATTRS = (
    (400, "c1", "Supplier", "LCSC"),
    (401, "c1", "Supplier Part", "C1525"),
    (402, "c1", "Manufacturer", "UNI-ROYAL"),
    (403, "c1", "Manufacturer Part", "0402WGF1002TCE"),
    (404, "c1", "Resistance (Ohms)", "10K"),
    (405, "c2", "Supplier", "LCSC"),
    (406, "c2", "Supplier Part", "C2892"),
    (407, "c2", "Manufacturer Part", "NE555N"),
    (408, "c2", "Manufacturer", "TI"),
)


def _attr_stream(*records: tuple[int, str, str, str]) -> bytes:
    """The tiny fixture + ``(ticket, parentId, key, value)`` ATTR records
    spliced into the board doc."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    attrs = "".join(
        f'{{"type":"ATTR","ticket":{t},"id":"{p}k{t}"}}||'
        f'{{"parentId":"{p}","layerId":3,"x":null,"y":null,'
        f'"key":"{k}","value":{json.dumps(v)},"valueVisible":false}}|\n'
        for t, p, k, v in records
    )
    stream = stream.replace(
        '{"type":"COMPONENT","ticket":60,"id":"c1"}',
        attrs + '{"type":"COMPONENT","ticket":60,"id":"c1"}',
    )
    return _zip(stream.encode("utf-8"))


def _catalog_stream() -> bytes:
    """The tiny fixture + the component ATTRs a real board carries."""
    return _attr_stream(*_CATALOG_ATTRS)


def test_import_keeps_each_components_catalog_identity(import_epro, design) -> None:
    """``Supplier Part`` lands on ``part_lcsc`` (the catalog join, the
    datasheet queue); value, MPN, manufacturer and the raw supplier code
    ride component meta onto the instance as ``part``."""
    result = import_epro(_catalog_stream(), slug="epro-cat-1")
    loaded = design(result.slug)
    insts = {c["refdes"]: c for c in loaded.board["components"]}
    r1, u1 = insts["R1"], insts["U1"]
    assert r1["part"] == "C1525"
    assert r1["label"] == "10K"
    assert r1["part_meta"] == {
        "value": "10K",
        "mpn": "0402WGF1002TCE",
        "mfr": "UNI-ROYAL",
        "supplier": "LCSC",
        "supplier_part": "C1525",
    }
    assert u1["part"] == "C2892"
    assert u1["label"] == "NE555N"
    assert set(loaded.footprints["missing"]) == {"C1525", "C2892"}
    assert {fp["name"] for fp in loaded.board["footprints"]} == {
        "R0603",
        "SOT-23-3_L2.9-W1.3-P0.95",
    }


def test_datasheet_pull_fires_for_imported_c_numbers(
    import_epro, host, design, import_edit
) -> None:
    """The ``datasheet_pull`` trigger (``datasheets.enqueue_pulls``) sees
    the imported C-numbers."""

    result = import_epro(_catalog_stream(), slug="epro-ds-1")
    board = import_edit(result.slug)
    assert sorted(c["part"] for c in design(result.slug).board["components"]) == [
        "C1525",
        "C2892",
    ]
    assert board.queue_datasheets(force=False)[0] == 2
    keys = sorted(
        j["idem_key"] for j in host.jobs.queued if j["job_type"] == "datasheet_pull"
    )
    assert keys == ["datasheet_pull:C1525", "datasheet_pull:C2892"]
    assert board.queue_datasheets(force=False)[0] == 0


def test_import_links_datasheets_the_store_already_has(
    import_epro, records, seed_parts, import_edit, pending_pulls
) -> None:
    """``datasheets.link_known`` runs inside the import: a datasheet ref
    already in the store — by ``meta.part_lcsc``, or by sharing the
    part's datasheet_url (the family case) — gets a ``datasheet-of``
    link per C-number, never a second copy."""
    from precis.vendor import catalog

    url = "https://datasheet.test/family.pdf"
    seed_parts(
        [
            catalog.normalize_jlcparts_row(
                {
                    "lcsc": 1525,
                    "manufacturer": "UNI-ROYAL",
                    "mfr_part": "0402WGF1002TCE",
                    "description": "10k 0402 resistor",
                    "basic": 1,
                    "stock": 100,
                    "package": "0402",
                    "datasheet": url,
                }
            ),
            catalog.normalize_jlcparts_row(
                {
                    "lcsc": 2892,
                    "manufacturer": "TI",
                    "mfr_part": "NE555N",
                    "description": "timer",
                    "basic": 0,
                    "stock": 5,
                    "package": "DIP-8",
                    "datasheet": url,  # one sheet for the family
                }
            ),
        ]
    )
    # A pull that already ran for C1525 — the ref it minted carries
    # part_lcsc + source_url; C2892's part names the SAME url (the
    # family-shared sheet), so it links rather than pulling a copy.
    ds = records.insert_ref(kind="datasheet", slug="ds-family", title="family")
    records.update_ref(ds.id, meta_patch={"source_url": url, "part_lcsc": "C1525"})

    result = import_epro(_catalog_stream(), slug="epro-ds-2")
    assert result.stats.get("datasheets_linked") == 2
    board = import_edit(result.slug)
    states = board.datasheet_states(result.ref_id)
    for lcsc in ("C1525", "C2892"):
        state = states[lcsc]
        assert state["datasheet"] == (ds.id, "ds-family"), lcsc
    assert pending_pulls(result.slug) == []


# ── part lookup (in-scope 1's last clause): mfr+MPN → C-number → parametric
def test_mpn_lookup_resolves_a_c_number_the_source_omitted(
    import_epro, design, seed_parts, import_edit
) -> None:
    """The component claims no ``Supplier Part`` but its Manufacturer Part
    names a catalog row — the resolved C-number joins the catalog (and the
    datasheet queue) exactly as if the source had printed it."""
    from precis.vendor import catalog

    seed_parts(
        [
            catalog.normalize_jlcparts_row(
                {
                    "lcsc": 777001,
                    "manufacturer": "TI",
                    "mfr_part": "NE555P",
                    "description": "timer",
                    "package": "DIP-8",
                }
            )
        ]
    )
    result = import_epro(
        _attr_stream(
            (500, "c2", "Manufacturer", "TI"),
            (501, "c2", "Manufacturer Part", "NE555P"),
        ),
        slug="epro-mpn-1",
    )
    insts = {i["refdes"]: i for i in design(result.slug).batch()["components"]}
    assert insts["U1"]["part"] == "C777001"
    assert insts["U1"]["part_meta"]["lcsc_source"] == "mfr"
    # The resolved number reaches the datasheet-pull trigger like a claimed one.
    assert import_edit(result.slug).queue_datasheets(force=False)[0] == 1


def test_mpn_match_wins_over_a_stale_supplier_part(
    import_epro, design, seed_parts
) -> None:
    """Manufacturer + MPN outrank the source's own C-number: the physical
    part IS its MPN; ``Supplier Part`` is only the listing it printed.
    A disagreement is a warning, not silence."""
    seed_parts(
        [
            {"lcsc": "C888888", "mfr": "TI", "mfr_part": "REAL-MPN"},
        ]
    )
    result = import_epro(
        _attr_stream(
            (500, "c2", "Supplier Part", "C000001"),
            (501, "c2", "Manufacturer", "TI"),
            (502, "c2", "Manufacturer Part", "REAL-MPN"),
        ),
        slug="epro-mpn-2",
    )
    insts = {i["refdes"]: i for i in design(result.slug).batch()["components"]}
    assert insts["U1"]["part"] == "C888888"
    assert insts["U1"]["part_meta"]["supplier_part"] == "C000001"  # source kept
    assert any("U1" in w and "C000001" in w and "C888888" in w for w in result.warnings)


def test_parametric_lookup_needs_a_unique_candidate(
    import_epro, design, seed_parts
) -> None:
    """The generic-passive fallback: value + the footprint's package token
    -> a UNIQUE catalog row. Two candidates resolve nothing — a guessed
    C-number pulls the wrong datasheet."""
    seed_parts(
        [
            {
                "lcsc": "C888001",
                "mfr": "UNI-ROYAL",
                "mfr_part": "0402-10k",
                "package": "0603",
                "params": {"Resistance": "10kΩ"},
            },
            {
                "lcsc": "C888002",
                "mfr": "UNI-ROYAL",
                "mfr_part": "0402-4k7",
                "package": "0603",
                "params": {"Resistance": "4.7kΩ"},
            },
        ]
    )
    stream = _attr_stream((500, "c1", "Resistance (Ohms)", "10k"))
    result = import_epro(stream, slug="epro-par-1")
    insts = {i["refdes"]: i for i in design(result.slug).batch()["components"]}
    # R1's footprint is R0603 -> package 0603; "10k" canons to 10e3 and
    # matches the 10kΩ row uniquely.
    assert insts["R1"]["part"] == "C888001"
    assert insts["R1"]["part_meta"]["lcsc_source"] == "parametric"

    # A second candidate at the same value makes it undecidable.
    seed_parts(
        [
            {
                "lcsc": "C888009",
                "mfr": "YAGEO",
                "mfr_part": "0603-10k-b",
                "package": "0603",
                "params": {"Resistance": "10K±1%"},
            },
        ]
    )
    result = import_epro(stream, slug="epro-par-2")
    insts = {i["refdes"]: i for i in design(result.slug).batch()["components"]}
    assert insts["R1"].get("part") is None


def test_a_local_footprint_matching_the_catalog_is_dropped(
    host, import_epro, design, handler
) -> None:
    """The DRY ruling: a local copy that is just the catalog footprint —
    same pad count, centres within tolerance, same pin map — is never
    stored; the instance resolves the cached C-number footprint. A
    genuinely different one is kept on the board."""
    mil = 0.0254
    # The fixture's SOT-23-3 footprint verbatim, pin map included — a pure
    # re-capture. (Pads are at (-40,-20)/(40,-20)/(0,35) mil; import
    # mirrors y.)
    host.catalog.put_footprint(
        "C2892",
        {
            "pads": [
                {
                    "number": "1",
                    "x": -40 * mil,
                    "y": 20 * mil,
                    "shape": "rect",
                    "w": 40 * mil,
                    "h": 60 * mil,
                },
                {
                    "number": "2",
                    "x": 40 * mil,
                    "y": 20 * mil,
                    "shape": "circle",
                    "w": 50 * mil,
                    "h": 50 * mil,
                    "drill": 25 * mil,
                },
                {
                    "number": "3",
                    "x": 0.0,
                    "y": -35 * mil,
                    "shape": "obround",
                    "w": 60 * mil,
                    "h": 30 * mil,
                },
            ],
            "pin_map": {
                "1": {"name": "VDD", "tags": []},
                "2": {"name": "GND", "tags": []},
                "3": {"name": "GND_3", "tags": []},
            },
        },
    )
    # C1525's cached footprint has a different pad count.
    host.catalog.put_footprint(
        "C1525", {"pads": [{"number": "1", "x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}]}
    )
    result = import_epro(_catalog_stream(), slug="epro-dd-1")
    loaded = design(result.slug)
    local = {fp["name"]: fp for fp in loaded.board["footprints"]}
    assert "SOT-23-3_L2.9-W1.3-P0.95" not in local
    assert "R0603" in local
    parts = {c["refdes"]: c for c in loaded.board["components"]}
    assert parts["U1"]["part"] == "C2892"

    # Resolve pads as the renderer does, with the imported local footprint first.
    target, ref = handler._read_target(result.slug)
    pads, _drills = padplace.board_pads(
        target.store.pcb_graph(ref.id)["instances"],
        target.store.pcb_footprints_for(ref.id),
        layers=[s["name"] for s in result.stackup],
        local_footprints=target.store.pcb_local_footprints_for(ref.id),
    )
    assert {p["pin"] for p in pads if p["refdes"] == "U1"} == {
        "VDD",
        "GND",
        "GND_3",
    }
    assert len(local["R0603"]["pads"]) != len(
        loaded.footprints["footprints"]["C1525"]["pads"]
    )


def test_a_local_footprint_near_miss_still_differs(host, import_epro, design) -> None:
    """A pad beyond the 0.05mm tolerance is 'differ', not 'match' —
    the dedup must not eat a genuinely edited land pattern."""
    mil = 0.0254
    pads = [
        {"number": "1", "x": -40 * mil, "y": 20 * mil, "w": 40 * mil, "h": 60 * mil},
        {"number": "2", "x": 40 * mil, "y": 20 * mil, "w": 50 * mil, "h": 50 * mil},
        {"number": "3", "x": 0.0, "y": -35 * mil + 0.2, "w": 60 * mil, "h": 30 * mil},
    ]
    footprint = {
        "pads": pads,
        "pin_map": {
            "1": {"name": "VDD", "tags": []},
            "2": {"name": "GND", "tags": []},
            "3": {"name": "GND_3", "tags": []},
        },
    }
    host.catalog.put_footprint("C2892", footprint)
    result = import_epro(_catalog_stream(), slug="epro-dd-2")
    loaded = design(result.slug)
    name = "SOT-23-3_L2.9-W1.3-P0.95"
    local = next(fp for fp in loaded.board["footprints"] if fp["name"] == name)
    pad = next(p for p in local["pads"] if p["pin"] == "3")
    cached = loaded.footprints["footprints"]["C2892"]
    catalog_pad = next(p for p in cached["pads"] if p["number"] == "3")
    assert abs(pad["y"] - catalog_pad["y"]) == pytest.approx(0.2)
    # and a within-tolerance move still matches
    pads[2]["y"] = -35 * mil + 0.04
    host.catalog.put_footprint("C2892", footprint)
    result = import_epro(_catalog_stream(), slug="epro-dd-3")
    assert name not in {fp["name"] for fp in design(result.slug).board["footprints"]}


def test_a_single_net_inner_pour_becomes_a_plane(
    import_epro, design, plane_rows
) -> None:
    """The right precis model for a pour: the far side re-pours it, and
    ``pcb_fixed_copper``'s CHECK (``track|via``) has no room for it
    anyway."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    inner = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2',
        '"netName":"GND","layerId":15,"width":0.2',
    )
    assert inner != stream
    result = import_epro(_zip(inner.encode("utf-8")), slug="epro-plane-1")
    assert result.planes == {"In1.Cu": "GND"}
    in1 = next(s for s in result.stackup if s["name"] == "In1.Cu")
    assert in1["role"] == "plane"
    assert in1["plane_net"] == "GND"
    # ...and the assignment is a real row, not just a stackup label: the
    # router reads pcb_planes, not the stackup's plane_net hint.
    assert {(p["layer"], p["net"]) for p in plane_rows(result.slug)} == {
        ("In1.Cu", "GND")
    }
    # The fixture also routes TEE on In1.Cu, so the plane stays routable:
    # a real board did exactly this on both inner layers, and stacking them
    # as pure planes halved the author's routing layers.
    assert in1.get("routable") is True
    stored = design(result.slug).board["meta"]["stackup_layers"]
    assert next(s for s in stored if s["name"] == "In1.Cu").get("routable") is True


def test_an_inner_pour_with_no_foreign_tracks_is_a_pure_plane(import_epro) -> None:
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    inner = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2',
        '"netName":"GND","layerId":16,"width":0.2',
    )
    assert inner != stream
    result = import_epro(_zip(inner.encode("utf-8")), slug="epro-plane-2")
    in2 = next(s for s in result.stackup if s["name"] == "In2.Cu")
    assert (in2["role"], in2.get("routable")) == ("plane", None)


def test_an_inner_pour_on_two_nets_stays_a_signal_layer(
    import_epro, plane_rows
) -> None:
    """Guessing which net "wins" would silently connect copper — and two
    board-covering fills on one layer ARE recorded (``pour_nets`` is the
    "mixed" case) but assigned to neither: one sheet cannot pour two
    nets."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    two = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2',
        '"netName":"GND","layerId":15,"width":0.2',
    ).replace(
        '{"type":"COMPONENT","ticket":60,"id":"c1"}',
        '{"type":"POUR","ticket":51,"id":"p2"}||{"netName":"SIG","layerId":15,'
        '"width":0.2,"name":"POUR2","order":1,"path":[["R",0,500,1000,500,0,0]],'
        '"pourType":{"pourType":"SOLID","fineness":8},"keepIsland":false}|\n'
        '{"type":"COMPONENT","ticket":60,"id":"c1"}',
    )
    result = import_epro(_zip(two.encode("utf-8")), slug="epro-2net")
    assert result.planes == {}
    in1 = next(s for s in result.stackup if s["name"] == "In1.Cu")
    assert in1["role"] == "signal"
    assert in1["pour_nets"] == ["GND", "SIG"]
    assert result.pour_nets == {"In1.Cu": ["GND", "SIG"]}
    assert any("2 nets" in w for w in result.warnings)
    assert any("none assigned" in w for w in result.warnings)
    assert plane_rows(result.slug) == []


def test_a_fixed_import_stores_the_inner_plane_fill(
    import_epro, handler, design, plane_rows
) -> None:
    """gr556943: on a frozen (``--copper fixed``) import an inner pour
    became only a ``pcb_planes`` row — a label, never copper, so the
    board showed no plane (``view='planes'``: "no pours stored yet").
    The import now pours the assignment and stores the fill."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    inner = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2',
        '"netName":"GND","layerId":15,"width":0.2',
    )
    assert inner != stream
    result = import_epro(_zip(inner.encode("utf-8")), slug="epro-plane-fill")
    pours = [
        r
        for r in (design(result.slug).routes or {}).get("copper", [])
        if r.get("ctype") == "pour"
    ]
    assert {(p["layer"], p["net"]) for p in pours} == {("In1.Cu", "GND")}
    assert all(len(p["polygon"]) >= 3 for p in pours)
    # The planes row stays — the router's skip-net decision reads it.
    assert {(p["layer"], p["net"]) for p in plane_rows(result.slug)} == {
        ("In1.Cu", "GND")
    }
    body = handler.get(id="epro-plane-fill", view="planes").body
    assert "no pours stored yet" not in body
    assert "In1.Cu" in body


def test_a_non_fixed_import_stores_no_fill(import_epro, design) -> None:
    """``--copper none`` is untouched: no authored copper lands, no pour
    is stored — the plane waits for a route to fill it."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    inner = stream.replace(
        '"netName":"GND","layerId":2,"width":0.2',
        '"netName":"GND","layerId":15,"width":0.2',
    )
    result = import_epro(
        _zip(inner.encode("utf-8")), slug="epro-plane-none", copper="none"
    )
    assert not any(
        r.get("ctype") == "pour"
        for r in (design(result.slug).routes or {}).get("copper", [])
    )


# ── the named pin reaches real copper ────────────────────────────────────
def test_an_imported_named_pin_reaches_real_copper(tiny_import, handler) -> None:
    """Acceptance criterion 3 on the IMPORTED footprint. ``U1`` pad 1 is
    named ``VDD`` by the schematic; the pad it addresses has to be the
    one at the source file's coordinates."""
    target, ref = handler._read_target(tiny_import.slug)
    graph = target.store.pcb_graph(ref.id)
    pin_to_net = {
        (m["refdes"], m["pin"]): n["name"] for n in graph["nets"] for m in n["members"]
    }
    pads, _drills = padplace.board_pads(
        graph["instances"],
        {},
        layers=[s["name"] for s in tiny_import.stackup],
        pin_to_net=pin_to_net,
        local_footprints=target.store.pcb_local_footprints_for(ref.id),
    )
    u1 = {p["pin"]: p for p in pads if p["refdes"] == "U1"}
    assert set(u1) == {"VDD", "GND", "GND_3"}
    assert u1["VDD"]["net"] == "SIG"
    assert u1["GND"]["net"] == "GND"
    # GND_3 is the renamed duplicate: a real pad, simply unconnected.
    assert u1["GND_3"].get("net") in (None, "")

    # ...and it is where the source put it, via padplace's own transform.
    design = epro.build_design(epro.read_archive(_zip()))[0]
    fp = next(f for f in design.footprints if f["name"] == "SOT-23-3_L2.9-W1.3-P0.95")
    local = next(p for p in fp["pads"] if p["pin"] == "1")
    inst = next(i for i in graph["instances"] if i["refdes"] == "U1")
    want = padplace.place_pad_point(local, inst)
    assert (u1["VDD"]["x"], u1["VDD"]["y"]) == pytest.approx(want, abs=1e-6)


def test_the_pad_numbers_survive_the_round_trip_into_the_db(
    tiny_import, design
) -> None:
    """The export half writes pad NUMBERS back out. If naming the pins
    had cost them, the file could not be regenerated."""
    fps = {fp["name"]: fp for fp in design(tiny_import.slug).board["footprints"]}
    sot = fps["SOT-23-3_L2.9-W1.3-P0.95"]
    assert sorted(p["pin"] for p in sot["pads"]) == ["1", "2", "3"]
    assert sot["pin_map"]["1"]["name"] == "VDD"


# ── the rest of the engine accepts the board ─────────────────────────────
def test_drc_runs_on_the_imported_board(tiny_import, handler) -> None:
    """Not "is clean" — an imported board with no routing has real
    findings. That the check RUNS is the criterion: a malformed feature or
    pad would raise instead."""
    body = handler.get(id=tiny_import.slug, view="drc").body
    assert "unrouted" in body or "clean" in body.lower()


def test_svg_renders_the_imported_board(tiny_import, handler) -> None:
    body = handler.get(id=tiny_import.slug, view="svg").body
    assert "<svg" in body
    # The board outline's own size, not a bbox around the two parts.
    assert "25.4" in body or "1000" in body


def test_route_enqueues_without_refusing(tiny_import, handler, design) -> None:
    """Routing is retired, so ``op='route'`` refuses with the retired
    message before any job work (gr515107). ``op='place'`` — the op that
    still exists — accepts the imported board's derived 4-layer stackup,
    which is the check that the import and the job ops agree."""
    with pytest.raises(BadInput, match="routing is retired"):
        handler.put(id=tiny_import.slug, args={"op": "route"})
    handler.put(
        id=tiny_import.slug,
        args={
            "nets": [
                {"name": n["name"], "current": 0.001}
                for n in design(tiny_import.slug).board["nets"]
            ]
        },
    )
    res = handler.put(id=tiny_import.slug, args={"op": "place"})
    assert "refus" not in res.body.lower()


# ── refusals ─────────────────────────────────────────────────────────────
def test_a_second_import_onto_the_same_slug_is_refused(
    import_epro, tiny_import
) -> None:
    """``pcb_apply`` EXTENDS: an existing refdes keeps its old position
    (so a moved part silently does not move) and features have no dedup
    key at all (so the outline and every hole would be duplicated). The
    refusal names both ways forward."""
    with pytest.raises(pcb_epro.EproImportError) as exc:
        import_epro(_zip(), slug=tiny_import.slug)
    msg = str(exc.value)
    assert "already exists" in msg
    assert "--update" in msg


def test_a_two_layer_board_is_refused_at_import_not_at_route(import_epro) -> None:
    """``op='place'``/``op='route'`` refuse a non-4-layer stackup, so
    importing one produces a board that cannot do the thing the import
    exists for. Refusing here names the layer count; refusing later names
    an op the user did not think they were choosing."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    two_layer = "\n".join(
        ln for ln in stream.splitlines() if '"layerType":"SIGNAL"' not in ln
    )
    with pytest.raises(pcb_epro.EproImportError) as exc:
        import_epro(_zip(two_layer.encode("utf-8")), slug="epro-2layer")
    msg = str(exc.value)
    assert "2 copper layers" in msg
    assert "me692624" in msg


def test_a_failure_after_the_design_writes_leaves_no_board(
    import_epro, host, monkeypatch
) -> None:
    """The design, the stackup and the planes land in ONE transaction.

    Without that, a failure between them leaves a board that got its
    instances and kept ``DEFAULT_STACKUP`` — which declares a GND plane on
    In1.Cu. So the half-done state is not "missing a stackup", it is a
    board actively claiming a plane the source file does not have, and
    nothing downstream could tell it apart from an authored one.
    """
    boom = RuntimeError("stackup write failed")

    def _explode(*_a: object, **_k: object) -> None:
        raise boom

    monkeypatch.setattr(ImportEdit, "pcb_set_stackup", _explode)
    with pytest.raises(RuntimeError, match="stackup write failed"):
        import_epro(_zip(), slug="epro-atomic")

    assert host.documents().thing("epro-atomic") is None, (
        "the design survived a failed stackup write — the board now claims "
        "DEFAULT_STACKUP's In1.Cu GND plane"
    )


# ── --update (slice 1c, AC6) ─────────────────────────────────────────────
_R2 = (
    '{"type":"COMPONENT","ticket":300,"id":"c3"}||{"layerId":1,"x":100,"y":100,'
    '"angle":0,"attrs":{"Unique ID":"gge3"},"locked":false}|\n'
    '{"type":"ATTR","ticket":301,"id":"c3e0"}||{"parentId":"c3","layerId":3,'
    '"x":100,"y":80,"key":"Designator","value":"R2","valueVisible":true}|\n'
    '{"type":"ATTR","ticket":302,"id":"c3e1"}||{"parentId":"c3","layerId":3,'
    '"x":null,"y":null,"key":"Footprint","value":"tiny000000000fp1",'
    '"valueVisible":false}|\n'
    '{"type":"ATTR","ticket":303,"id":"c3e2"}||{"parentId":"c3","layerId":3,'
    '"x":null,"y":null,"key":"Device","value":"tiny000000000dv1",'
    '"valueVisible":false}|\n'
    '{"type":"PAD_NET","ticket":304,"id":"[\\"PAD_NET\\",\\"c3\\",\\"1\\",'
    '\\"e7\\"]"}||{"padNet":"SIG","padLen":null,"attrsMap":{}}|\n'
)


def _edited(*, move_r1: bool = False, add_r2: bool = False, drop_u1: bool = False):
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    if move_r1:
        stream = stream.replace(
            '"layerId":1,"x":300,"y":150,"angle":90',
            '"layerId":1,"x":340,"y":150,"angle":0',
        )
    if drop_u1:
        stream = "".join(
            line
            for line in stream.splitlines(keepends=True)
            if '"c2' not in line and '\\"c2\\"' not in line
        )
    if add_r2:
        # Inside the PCB document (right after R1's records): the stream
        # holds seven documents, and appending at the end would put R2 in
        # a symbol.
        anchor = '"key":"Device","value":"tiny000000000dv1","valueVisible":false}|\n'
        assert stream.count(anchor) == 1
        stream = stream.replace(anchor, anchor + _R2)
    return _zip(stream.encode("utf-8"))


def _pose(store, ref_id: int) -> dict[str, tuple]:
    return {
        i["refdes"]: (round(i["x"], 4), round(i["y"], 4), i["rot"], i["layer"])
        for i in store.pcb_graph(ref_id)["instances"]
    }


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_moves_adds_and_reports_without_duplicating_features(
    store, imported
) -> None:
    """AC6: moving a part updates exactly that pose, a new part is added,
    a removed one is REPORTED and kept, and the outline and hole are not
    duplicated."""
    before = _pose(store, imported.ref_id)
    n_features = len(store.pcb_features_list(imported.ref_id))

    result = pcb_epro.import_epro(
        store,
        _edited(move_r1=True, add_r2=True, drop_u1=True),
        slug=imported.slug,
        update=True,
    )
    plan = result.update
    assert plan is not None
    assert [m[0] for m in plan.moved] == ["R1"]
    assert plan.added == ["R2"]
    assert plan.removed == ["U1"]

    after = _pose(store, imported.ref_id)
    assert after["U1"] == before["U1"], "a part missing from the source moved"
    assert after["R1"] != before["R1"]
    assert after["R1"][2] == 0.0
    assert set(after) == {"R1", "U1", "R2"}
    assert len(store.pcb_features_list(imported.ref_id)) == n_features
    members = {
        (m["refdes"], m["pin"]): n["name"]
        for n in store.pcb_graph(imported.ref_id)["nets"]
        for m in n["members"]
    }
    assert members[("R2", "1")] == "SIG"
    assert ("U1", "VDD") in members, "a removed part's connections were dropped"


@pytest.mark.db_only(reason="built on documents in a later step")
def test_an_unchanged_update_changes_nothing(store, imported) -> None:
    before = _pose(store, imported.ref_id)
    result = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    plan = result.update
    assert plan is not None
    assert (plan.moved, plan.added, plan.removed, plan.rewired) == ([], [], [], [])
    assert (plan.features_added, plan.features_missing) == (0, 0)
    # The stored footprints round-trip through JSONB unchanged, so a
    # re-read of the same source refreshes none of them.
    assert (plan.footprints_refreshed, plan.footprints_differ) == ([], [])
    assert _pose(store, imported.ref_id) == before


def _set_stored_footprint(store, ref_id: int, name: str, column: str, value) -> None:
    from psycopg.types.json import Jsonb

    with store.pool.connection() as conn:
        n = conn.execute(
            f"UPDATE pcb_local_footprints SET {column} = %s "
            "WHERE ref_id = %s AND name = %s",
            (Jsonb(value), ref_id, name),
        ).rowcount
        conn.commit()
    assert n == 1


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_refreshes_a_footprint_whose_geometry_changed(store, imported) -> None:
    """heater-base-test: C27-29 kept the pad-extent courtyard an older
    reader stored, because --update never rewrote an existing footprint."""
    stored = store.pcb_local_footprints_for(imported.ref_id)
    name = sorted(stored)[0]
    fresh = stored[name]["courtyard"]
    _set_stored_footprint(
        store, imported.ref_id, name, "courtyard", {"bbox": [-0.1, -0.1, 0.1, 0.1]}
    )
    result = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    assert result.update is not None
    assert result.update.footprints_refreshed == [name]
    assert f"  refreshed footprint {name}" in result.update.lines()
    assert store.pcb_local_footprints_for(imported.ref_id)[name]["courtyard"] == fresh


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_does_not_apply_a_footprint_whose_pin_map_changed(
    store, imported
) -> None:
    stored = store.pcb_local_footprints_for(imported.ref_id)
    name = sorted(stored)[0]
    renamed = {
        pad: {**entry, "name": f"X{pad}"}
        for pad, entry in stored[name]["pin_map"].items()
    }
    _set_stored_footprint(store, imported.ref_id, name, "pin_map", renamed)
    result = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    assert result.update is not None
    assert result.update.footprints_differ == [name]
    assert result.update.footprints_refreshed == []
    assert store.pcb_local_footprints_for(imported.ref_id)[name]["pin_map"] == renamed


def test_a_dry_run_update_reports_and_writes_nothing(
    import_epro, tiny_import, design
) -> None:
    before = design(tiny_import.slug).poses
    result = import_epro(
        _edited(move_r1=True, add_r2=True),
        slug=tiny_import.slug,
        update=True,
        dry_run=True,
    )
    assert result.update is not None
    assert [m[0] for m in result.update.moved] == ["R1"]
    assert result.update.added == ["R2"]
    assert design(tiny_import.slug).poses == before


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_keeps_the_first_import_date_and_stamps_the_update(
    store, imported
) -> None:
    first = store.get_ref(kind="pcb", id=imported.slug).meta["epro"]
    pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    meta = store.get_ref(kind="pcb", id=imported.slug).meta["epro"]
    assert meta["imported_at"] == first["imported_at"]
    assert meta["updated_at"]


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_backfills_a_null_part_lcsc(store) -> None:
    """gr519747: boards imported before a7863eda3 (heater-base-test,
    taz15-blank) dropped ``part_lcsc`` on purpose — every part is NULL.
    A re-import with --update fills the join column, ``label`` and
    ``part_meta`` from the source's ATTRs, on the SAME board, without
    moving a pose; a part that already has a number is never touched."""
    first = pcb_epro.import_epro(store, _zip(), slug="epro-bf-1")
    insts = {i["refdes"]: i for i in store.pcb_graph(first.ref_id)["instances"]}
    assert insts["R1"]["part_lcsc"] is None  # the pre-a7863eda3 state
    before = _pose(store, first.ref_id)
    # Catalog rows so _pcb_reconcile_part_edges can mint the part refs a
    # 'contains' edge needs; MPNs differ from the source's on purpose so
    # the claimed C-number wins and no lcsc_source is stamped.
    store.parts_import(
        [
            {"lcsc": "C1525", "mfr": "UNI-ROYAL", "mfr_part": "OTHER-1"},
            {"lcsc": "C2892", "mfr": "TI", "mfr_part": "OTHER-2"},
        ]
    )

    dry = pcb_epro.import_epro(
        store, _catalog_stream(), slug="epro-bf-1", update=True, dry_run=True
    )
    assert dry.update is not None
    assert sorted(dry.update.parts_lcsc_filled) == ["R1", "U1"]
    insts = {i["refdes"]: i for i in store.pcb_graph(first.ref_id)["instances"]}
    assert insts["R1"]["part_lcsc"] is None, "a dry run wrote nothing"

    result = pcb_epro.import_epro(
        store, _catalog_stream(), slug="epro-bf-1", update=True
    )
    assert result.ref_id == first.ref_id  # no new board
    plan = result.update
    assert plan is not None
    assert sorted(plan.parts_lcsc_filled) == ["R1", "U1"]
    assert plan.parts_lcsc_kept == 0 and plan.parts_lcsc_missing == []
    assert (
        "  part_lcsc: 2 part(s) filled from the source, 0 already had one, "
        "0 name none; 2 label(s) and 2 part-meta blob(s) filled on the "
        "same rows" in plan.lines()
    )
    assert _pose(store, first.ref_id) == before  # poses unchanged
    insts = {i["refdes"]: i for i in store.pcb_graph(first.ref_id)["instances"]}
    assert insts["R1"]["part_lcsc"] == "C1525"
    assert insts["R1"]["label"] == "10K"
    assert insts["R1"]["part"] == {
        "value": "10K",
        "mpn": "0402WGF1002TCE",
        "mfr": "UNI-ROYAL",
        "supplier": "LCSC",
        "supplier_part": "C1525",
    }
    assert insts["U1"]["part_lcsc"] == "C2892"
    assert insts["U1"]["label"] == "NE555N"
    # The same apply pass saw the filled numbers: the board's contains
    # edges (and card) are current without a second apply.
    with store.pool.connection() as conn:
        edges = {
            tuple(r[0]["refdes"]): int(r[1])
            for r in conn.execute(
                "SELECT l.meta, l.dst_ref_id FROM links l "
                "JOIN refs r ON r.ref_id = l.dst_ref_id "
                "WHERE l.src_ref_id = %s AND l.relation = 'contains' "
                "AND r.kind = 'part'",
                (first.ref_id,),
            ).fetchall()
        }
    assert set(edges) == {("R1",), ("U1",)}

    # A non-NULL part_lcsc survives a re-update, even when the source now
    # claims a different number.
    second = pcb_epro.import_epro(
        store,
        _attr_stream(
            (500, "c1", "Supplier Part", "C999999"),
            (501, "c2", "Supplier Part", "C999998"),
        ),
        slug="epro-bf-1",
        update=True,
    )
    assert second.update is not None
    assert second.update.parts_lcsc_kept == 2
    assert second.update.parts_lcsc_filled == []
    insts = {i["refdes"]: i for i in store.pcb_graph(first.ref_id)["instances"]}
    assert insts["R1"]["part_lcsc"] == "C1525"
    assert insts["U1"]["part_lcsc"] == "C2892"


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_backfill_never_overwrites_authored_identity(store) -> None:
    """The fill applies the same never-overwrite rule as ``part_lcsc``:
    a label or ``meta.part`` already on the row is kept — only the
    refdes-fallback label and an absent ``meta.part`` take the source's.
    A part the source names no C-number for keeps NULL (``lcsc_source``
    resolution found nothing) and is counted as missing."""
    first = pcb_epro.import_epro(store, _zip(), slug="epro-bf-2")
    # R1 carries a user-edited label and part blob on a still-NULL
    # part_lcsc — the state a hand-corrected stale board is in.
    with store.pool.connection() as conn:
        conn.execute(
            "UPDATE pcb_components SET label = 'hand-set', "
            "meta = meta || %s::jsonb WHERE component_id = ("
            "  SELECT component_id FROM pcb_instances "
            "  WHERE ref_id = %s AND refdes = 'R1' AND retired_at IS NULL)",
            (json.dumps({"part": {"note": "kept"}}), first.ref_id),
        )
        conn.commit()
    # R1's source ATTRs claim a C-number; U1's carry only an MPN that
    # resolves to nothing on this catalog — no lcsc anywhere.
    result = pcb_epro.import_epro(
        store,
        _attr_stream(
            (500, "c1", "Supplier Part", "C1525"),
            (501, "c1", "Resistance (Ohms)", "10k"),
            (502, "c2", "Manufacturer Part", "NE555N"),
        ),
        slug="epro-bf-2",
        update=True,
    )
    plan = result.update
    assert plan is not None
    assert plan.parts_lcsc_filled == ["R1"]
    assert plan.parts_lcsc_missing == ["U1"]
    assert plan.parts_lcsc_kept == 0
    insts = {i["refdes"]: i for i in store.pcb_graph(first.ref_id)["instances"]}
    assert insts["R1"]["part_lcsc"] == "C1525"  # the join column fills
    assert insts["R1"]["label"] == "hand-set"  # user label kept
    assert insts["R1"]["part"] == {"note": "kept"}  # user part blob kept
    assert insts["U1"]["part_lcsc"] is None
    assert insts["U1"]["label"] == "NE555N"  # fallback label fills
    assert insts["U1"]["part"] == {"mpn": "NE555N"}  # absent part blob fills


def test_update_onto_a_missing_slug_is_refused(import_epro) -> None:
    """A typo'd slug must not quietly become a second board."""
    with pytest.raises(pcb_epro.EproImportError, match="without --update"):
        import_epro(_zip(), slug="epro-nope", update=True)


def test_update_onto_a_board_that_was_not_imported_is_refused(
    import_epro, make_design
) -> None:
    make_design("epro-hand")
    with pytest.raises(pcb_epro.EproImportError, match="not imported"):
        import_epro(_zip(), slug="epro-hand", update=True)


def test_update_from_a_different_board_is_refused(
    import_epro, tiny_import, host
) -> None:
    """Matching parts by refdes across two boards would move R1 of one
    onto R1 of the other."""
    with edit_design(host, tiny_import.slug) as loaded:
        loaded.board["meta"]["epro"]["board_uuid"] = "other"
    with pytest.raises(pcb_epro.EproImportError, match="other"):
        import_epro(_zip(), slug=tiny_import.slug, update=True)


def test_a_board_with_no_outline_is_refused(import_epro) -> None:
    """Every geometry consumer otherwise falls back to
    ``export.board_bbox``'s rectangle around the placed parts, which is
    not the board. Pinned in the reader too; re-checked here because the
    import is where a user meets it."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    no_outline = stream.replace(
        '"layerId":11,"width":10,"path"', '"layerId":13,"width":10,"path"'
    )
    with pytest.raises(epro.EproError, match="outline"):
        import_epro(_zip(no_outline.encode("utf-8")), slug="epro-noout")


# ── dry run ──────────────────────────────────────────────────────────────
def test_dry_run_reports_everything_and_writes_nothing(import_epro, host) -> None:
    """A user needs to see the warnings and counts BEFORE committing a
    board — and a dry run that reported different numbers than the import
    would be worse than none."""
    dry = import_epro(_zip(), slug="epro-dry", dry_run=True)
    assert dry.ref_id == 0
    assert dry.created is False
    assert host.documents().thing("epro-dry") is None

    wet = import_epro(_zip(), slug="epro-dry-2")
    assert dry.stats == wet.stats
    assert dry.stackup == wet.stackup
    assert dry.planes == wet.planes
    assert dry.warnings == wet.warnings


# ── the real board, when someone points at one ───────────────────────────
@pytest.mark.skipif(
    not os.environ.get("PRECIS_EPRO_FIXTURE"),
    reason="set PRECIS_EPRO_FIXTURE=/path/to/real.epro2 to run",
)
def test_a_real_board_imports_at_full_scale(import_epro, handler, design) -> None:
    """Not in CI: a real board is large and usually proprietary. This is
    the only check that the write path survives real scale — 140
    components, 20 footprints and 599 connections in one ``pcb_apply``,
    where the fixture has 2/2/3.

    Asserts shape, never the board's own numbers: it is Reto's file, it
    changes, and a test pinned to its component count would fail on the
    next export for no useful reason.
    """
    data = pathlib.Path(os.environ["PRECIS_EPRO_FIXTURE"]).read_bytes()
    project = epro.read_archive(data)
    boards = project.by_type("PCB")
    result = import_epro(
        data,
        slug="epro-real",
        board_uuid=boards[-1].uuid if len(boards) > 1 else None,
    )

    assert result.stats["components"] > 50, "a real board, not a fragment"
    assert result.stats["connections"] > result.stats["components"]

    # Slice 1c at real scale: the report runs, measures copper on most
    # nets, and sees the pads (no "gaps are partial" note). Printed under
    # -s because reading it is the point of running this test at all.
    from precis_pcb import copper_report

    assert result.copper is not None
    assert result.copper.notes == []
    assert len(result.copper.nets) > 10
    print("\n" + "\n".join(copper_report.render(result.copper)))

    target, ref = handler._read_target(result.slug)
    graph = target.store.pcb_graph(ref.id)
    assert len(graph["instances"]) == result.stats["components"]

    # Referential integrity at scale: pcb_apply would happily create a
    # pin row for a name nothing else uses, so a connection that missed
    # its pin becomes a net nobody can route rather than an error.
    members = [(m["refdes"], m["pin"]) for n in graph["nets"] for m in n["members"]]
    assert len(members) == result.stats["connections"]
    assert len(set(members)) == len(members), "a duplicated connection"

    # Every pad of every instance resolves through the imported pin maps.
    pads, _drills = padplace.board_pads(
        graph["instances"],
        {},
        layers=[s["name"] for s in result.stackup],
        local_footprints=target.store.pcb_local_footprints_for(ref.id),
    )
    assert pads, "no imported pad reached board copper"
    placed = {p["refdes"] for p in pads}
    assert len(placed) == result.stats["components"]

    # ...and every one of them lands inside the board outline. A frame
    # bug shows up here and nowhere else.
    outline = next(
        f for f in design(result.slug).board["features"] if f["ftype"] == "outline"
    )
    xs = [p[0] for p in outline["geom"]["path"]]
    ys = [p[1] for p in outline["geom"]["path"]]
    for p in pads:
        assert min(xs) - 1.0 <= p["x"] <= max(xs) + 1.0, f"{p['refdes']} off board"
        assert min(ys) - 1.0 <= p["y"] <= max(ys) + 1.0, f"{p['refdes']} off board"


def test_an_import_measures_the_source_copper_against_its_pads(tiny_import) -> None:
    """Slice 1c: the import's copper is measured, not kept. Read back from
    the DB, so the pads closing the gaps are the ones every later reader
    sees — and with pads present there is no "gaps are partial" note."""
    rep = tiny_import.copper
    assert rep is not None
    assert rep.nets, "the fixture's tracks and via produced no measurement"
    assert rep.notes == []
    measured = {c.measured.net for c in rep.nets}
    assert "SIG" in measured


def test_a_dry_run_reports_the_same_copper_as_the_real_import(import_epro) -> None:
    """``--dry-run`` promises the real import's report. It measured gaps
    without pads (there is no written board to read them from) until
    2026-10-02, when the real board's dry run on prod said so in a note
    and the real import did not; it now places the pads in memory."""
    from precis_pcb import copper_report

    dry = import_epro(_zip(), slug="epro-dry-copper", dry_run=True)
    real = import_epro(_zip(), slug="epro-real-copper")
    assert dry.copper is not None and real.copper is not None
    assert dry.copper.notes == []
    assert copper_report.render(dry.copper) == copper_report.render(real.copper)


def test_the_copper_report_follows_the_current_spec(
    tiny_import, handler, import_edit
) -> None:
    """The point of re-running it: annotate a net, and the rule the report
    compares against moves with it."""
    before = pcb_epro.report_copper(
        import_edit(tiny_import.slug), _zip(), slug=tiny_import.slug
    )
    sig = next(c for c in before.nets if c.measured.net == "SIG")
    assert sig.rules is not None
    handler.put(id=tiny_import.slug, args={"nets": [{"name": "SIG", "current": 5.0}]})
    after = pcb_epro.report_copper(
        import_edit(tiny_import.slug), _zip(), slug=tiny_import.slug
    )
    sig_after = next(c for c in after.nets if c.measured.net == "SIG")
    assert sig_after.rules is not None
    assert sig_after.rules.track_width_mm > sig.rules.track_width_mm


def test_a_copper_report_on_a_missing_slug_is_refused(import_edit) -> None:
    with pytest.raises(pcb_epro.EproImportError, match="import the board first"):
        pcb_epro.report_copper(
            import_edit("never-imported"), _zip(), slug="never-imported"
        )


def test_dry_run_still_refuses(import_epro) -> None:
    """A refusal a dry run did not report would be a nasty surprise on
    the real import."""
    stream = (_FIXTURE / "board.epru").read_text(encoding="utf-8")
    two_layer = "\n".join(
        ln for ln in stream.splitlines() if '"layerType":"SIGNAL"' not in ln
    )
    with pytest.raises(pcb_epro.EproImportError):
        import_epro(_zip(two_layer.encode("utf-8")), slug="epro-dry-3", dry_run=True)


def _routed_synthetic_zip() -> bytes:
    return _zip((_FIXTURE / "routed-board.epru").read_bytes())


def test_routed_intake_keeps_each_source_line_and_arc_as_fixed_copper(
    import_epro, design
):
    data = _routed_synthetic_zip()
    result = import_epro(data, slug="intake-bendy")
    copper = design(result.slug).fixed_copper
    tracks = [r for r in copper if r["ctype"] == "track"]
    assert len(tracks) == 2  # two source LINE/ARC records, not one chained run
    assert result.stats["source_track_records"] == 2
    assert result.counts["fixed_copper"] == 3
    assert all(r["net"] == "SIG" and r["layer"] == "F.Cu" for r in tracks)
    assert sorted(s["shape"] for r in tracks for s in r["segments"]) == ["arc", "line"]
    assert len([r for r in copper if r["ctype"] == "via"]) == 1


def test_routed_intake_arc_geometry_and_preview_are_lossless(
    import_epro, handler, design
):
    import re

    result = import_epro(_routed_synthetic_zip(), slug="intake-arc-oracle")
    before = design(result.slug).fixed_copper
    arc = next(
        s
        for r in before
        if r["ctype"] == "track"
        for s in r["segments"]
        if s["shape"] == "arc"
    )
    assert arc["start"] == pytest.approx([2.54, 11.43])
    assert arc["end"] == pytest.approx([3.81, 10.16])
    assert arc["center"] == pytest.approx([2.54, 10.16])
    assert arc["cw"] is True
    assert all(
        r["width_mm"] == pytest.approx(0.254) for r in before if r["ctype"] == "track"
    )
    assert all(r["generator_name"] == "__epro_source" for r in before)
    graph_before = design(result.slug).batch()
    legacy_before = handler.get(id=f"{result.slug}#U1").body
    pinout_before = handler.get(id=f"{result.slug}#U1", view="pinout").body
    preview = handler.get(
        id=f"{result.slug}#U1",
        view="pinout-preview",
        args={"pins": [{"name": "DRAFT_CLK", "pad": "1"}]},
    )
    assert "DRAFT_CLK" in preview.body
    assert design(result.slug).fixed_copper == before
    assert design(result.slug).batch() == graph_before
    assert handler.get(id=f"{result.slug}#U1").body == legacy_before
    assert handler.get(id=f"{result.slug}#U1", view="pinout").body == pinout_before
    svg = handler.get(id=result.slug, view="svg").body
    assert re.search(r"A [\d.]+ [\d.]+ 0 [01] [01] [\d.,-]+", svg), svg[:500]


def test_routed_intake_none_and_dry_run_do_not_write_copper(import_epro, host, design):
    dry = import_epro(_routed_synthetic_zip(), slug="intake-dry", dry_run=True)
    assert host.documents().thing("intake-dry") is None
    assert dry.stats["source_track_records"] == 2
    no = import_epro(_routed_synthetic_zip(), slug="intake-none", copper="none")
    assert design(no.slug).fixed_copper == []


def test_routed_intake_copper_failure_rolls_back_design(import_epro, host, monkeypatch):
    def refuse(*args, **kwargs):
        # Confirm preceding design writes exist in the SAME transaction.
        conn = kwargs["conn"]
        assert conn.design.board["components"]
        raise RuntimeError("synthetic copper write failure")

    monkeypatch.setattr(ImportEdit, "pcb_fixed_copper_put", refuse)
    with pytest.raises(RuntimeError, match="synthetic copper write failure"):
        import_epro(_routed_synthetic_zip(), slug="intake-atomic")
    assert host.documents().thing("intake-atomic") is None
    assert host.documents().names("intake-atomic/") == []


def test_routed_intake_fixed_partial_update_refuses_before_write(import_epro, host):
    with pytest.raises(pcb_epro.EproImportError, match="fresh slug"):
        import_epro(
            _routed_synthetic_zip(),
            slug="intake-no-update",
            update=True,
            copper="fixed",
        )
    assert host.documents().thing("intake-no-update") is None


def test_routed_intake_preserves_explicit_copper_only_net_names(import_epro, design):
    result = import_epro(_zip(), slug="intake-copper-nets")
    copper = design(result.slug).fixed_copper
    assert any(r["net"] == "TEE" for r in copper)
    assert "TEE" in {n["name"] for n in design(result.slug).board["nets"]}


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_retires_legacy_part_owned_hole_features(store, imported) -> None:
    """A board imported before holes lived on the footprint has R1's hole as
    an absolute part-owned feature and no footprint holes. ``--update``
    restores the footprint holes and retires that feature so the hole is not
    doubled (and now follows R1)."""
    ref_id = imported.ref_id
    _set_stored_footprint(store, ref_id, "R0603", "holes", [])
    store.pcb_apply(
        slug=imported.slug,
        title="Tiny",
        components=[],
        nets=[],
        connections=[],
        features=[
            {
                "ftype": "mounting_hole",
                "x": 1.0,
                "y": 2.0,
                "geom": {"diameter": 0.508, "part": "R1"},
            }
        ],
    )
    assert any(
        (f["geom"] or {}).get("part") == "R1" for f in store.pcb_features_list(ref_id)
    )

    result = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)

    assert result.update is not None
    assert len(result.update.legacy_hole_features) == 1
    assert not [
        f for f in store.pcb_features_list(ref_id) if (f["geom"] or {}).get("part")
    ]
    assert store.pcb_local_footprints_for(ref_id)["R0603"]["holes"] == [
        pytest.approx({"x": 1.016, "y": -0.508, "dia_mm": 0.508})
    ]
    again = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    assert again.update is not None and again.update.legacy_hole_features == []


@pytest.mark.db_only(reason="built on documents in a later step")
def test_update_warns_about_measures_on_retired_hole_features(store, imported) -> None:
    """An ``align`` measure naming a legacy hole by ``feature_id`` goes
    unresolved when ``--update`` retires that feature: dry-run and real both
    name the measure, feature and part; the measure itself is left alone."""
    ref_id = imported.ref_id
    _set_stored_footprint(store, ref_id, "R0603", "holes", [])
    store.pcb_apply(
        slug=imported.slug,
        title="Tiny",
        components=[],
        nets=[],
        connections=[],
        features=[
            {
                "ftype": "mounting_hole",
                "x": 1.0,
                "y": 2.0,
                "geom": {"diameter": 0.508, "part": "R1"},
            }
        ],
    )
    fid = next(
        int(f["feature_id"])
        for f in store.pcb_features_list(ref_id)
        if (f["geom"] or {}).get("part") == "R1"
    )
    store.pcb_apply(
        slug=imported.slug,
        title="Tiny",
        components=[],
        nets=[],
        connections=[],
        features=[],
        measures=[
            {
                "metric": "proximity",
                "strength": "hard",
                "goal": 0,
                "operands": [{"instance": "R1"}, {"feature_id": fid}],
            }
        ],
    )
    before = store.pcb_measures_list(ref_id)
    assert len(before) == 1

    dry = pcb_epro.import_epro(
        store, _zip(), slug=imported.slug, update=True, dry_run=True
    )
    assert dry.update is not None
    assert len(dry.update.legacy_hole_measures) == 1
    for text in (dry.update.legacy_hole_measures[0], "\n".join(dry.update.lines())):
        assert f"measure #{before[0]['measure_id']}" in text
        assert f"feature {fid}" in text
        assert "part R1" in text
    assert store.pcb_measures_list(ref_id) == before

    real = pcb_epro.import_epro(store, _zip(), slug=imported.slug, update=True)
    assert real.update is not None
    assert len(real.update.legacy_hole_measures) == 1
    assert "redundant" in "\n".join(real.update.lines())
    assert store.pcb_measures_list(ref_id) == before


# ── through-hole drills end to end (taz15-blank, 2026-10-13) ────────────
_THT_FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "pcb_epro_tht"


def _tht_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("project2.json", (_FIXTURE / "project2.json").read_bytes())
        zf.writestr("board.epru", (_THT_FIXTURE / "board.epru").read_bytes())
    return buf.getvalue()


def test_tht_drills_survive_import_into_the_fab_render(
    import_epro, handler, design
) -> None:
    """Reto on taz15-blank (2026-10-13): SW3, the headers, every drilled
    pad rendered as solid copper — the holes were stored
    (``pcb_local_footprints`` kept each pad's ``drill``) but never reached
    ``model['drills']`` on the ``level='fab'`` path, whose PTH file then
    carried vias alone. This pins the whole chain — parse, store,
    viewer — on a board with a THT switch (top, rotated 90°, one slotted
    pin), a 2x2 header (bottom, rotated), a footprint-level NPTH and a
    board-level NPTH pad."""
    # -- parse: drills, the slot and both kinds of bare hole are read
    project = epro.read_archive(_tht_zip())
    board = project.by_type("PCB")[0]
    source, _frame = epro.build_design(project, board)
    fps = {f["name"]: f for f in source.footprints}
    sw = fps["SW-TH_TEST"]
    assert sorted(p["drill"] for p in sw["pads"]) == pytest.approx(
        [0.6096, 0.6096, 0.762]
    )
    assert next(p for p in sw["pads"] if p.get("slot"))["slot"] == pytest.approx(
        {"w": 0.6096, "h": 1.524}
    )
    assert [h["dia_mm"] for h in sw["holes"]] == pytest.approx([1.016])
    assert len(fps["HDR-TH_2x2"]["pads"]) == 4
    assert all(p.get("drill") for p in fps["HDR-TH_2x2"]["pads"])
    assert len(source.features) == 2  # outline + the one board-level NPTH

    # -- store: drill AND slot come back off pcb_local_footprints
    result = import_epro(_tht_zip(), slug="epro-tht")
    stored = {fp["name"]: fp for fp in design(result.slug).board["footprints"]}
    sw_stored = {p["pin"]: p for p in stored["SW-TH_TEST"]["pads"]}
    assert all(p.get("drill") for p in sw_stored.values())
    assert sw_stored["2"]["slot"] == pytest.approx({"w": 0.6096, "h": 1.524})
    assert len(stored["SW-TH_TEST"]["holes"]) == 1
    assert all(p.get("drill") for p in stored["HDR-TH_2x2"]["pads"])

    # -- the fab model: every drilled pad drills the PTH file, both NPTH
    #    holes drill the NPTH one
    target, _ = handler._read_target(result.slug)
    model, _warnings = target._fab_svg_model(result.ref_id, "epro-tht")
    drills = model["drills"]
    plated = [d for d in drills if d.get("plated", True)]
    unplated = [d for d in drills if not d.get("plated", True)]
    assert len(plated) == 7  # SW1's three pins + J1's four
    assert len(unplated) == 2  # npth1 + SW1's footprint hole
    slots = [d for d in plated if d.get("slot")]
    assert len(slots) == 1
    (x1, y1), (x2, y2) = slots[0]["slot"]
    assert math.hypot(x2 - x1, y2 - y1) == pytest.approx(1.524 - 0.6096)
    # DRC sees the same drills off the pad rows, not off this list:
    # annular-ring / via-pad-keepout read pad["drill"].
    from precis_pcb import drc

    assert len(drc._drilled_pad_ring_items(model)) == 7

    # -- the viewer payload itself: the gerber round-trip, not the model
    svg = handler.get(id="epro-tht", view="svg", args={"level": "fab"}).body
    # Anchored at the title start: "NPTH ·" contains "PTH ·" as a substring.
    assert svg.count("<title>PTH · ") == 6  # round plated drills
    assert svg.count("<title>NPTH · ") == 2
    assert svg.count('class="drill-slot"') == 1


def _dangling_design() -> epro.Design:
    """SIG joins two pads; CN4_1 is EasyEDA's self-named net on one unwired
    pad; S$151 is a net no pad joins; TRK is one pad with a source track."""
    design = epro.Design(
        components=[
            {"refdes": "U1", "pins": [{"name": n} for n in ("1", "2", "3")]},
            {"refdes": "U2", "pins": [{"name": "1"}]},
        ],
        nets=[{"name": n} for n in ("SIG", "CN4_1", "S$151", "TRK")],
        connections=[
            {"net": "SIG", "refdes": "U1", "pin": "1"},
            {"net": "SIG", "refdes": "U2", "pin": "1"},
            {"net": "CN4_1", "refdes": "U1", "pin": "2"},
            {"net": "TRK", "refdes": "U1", "pin": "3"},
        ],
    )
    design.stats = {"nets": 4, "connections": 4}
    return design


def test_import_drops_nets_with_fewer_than_two_pins() -> None:
    """gr492989, Reto 2026-10-18: a net with fewer than 2 pins is nothing,
    so the importer does not create one. Its lone pin is marked ``unused``
    (pad kept, no unconnected-pin warn) and both are listed in the result."""
    design = _dangling_design()
    dropped, unused = pcb_epro.drop_dangling_nets(design, keep={"TRK"})
    assert dropped == ["CN4_1", "S$151"]
    assert unused == ["U1.2"]
    assert [n["name"] for n in design.nets] == ["SIG", "TRK"]
    assert {c["net"] for c in design.connections} == {"SIG", "TRK"}
    pins = {p["name"]: p for p in design.components[0]["pins"]}
    assert pins["2"].get("unused") is True
    assert not pins["1"].get("unused") and not pins["3"].get("unused")
    assert design.stats == {"nets": 2, "connections": 3}
    result = pcb_epro.ImportResult(
        slug="x", ref_id=0, created=False, dropped_nets=dropped, unused_pins=unused
    )
    assert result.dropped_lines() == [
        "2 net(s) with fewer than 2 pins and no copper not imported: CN4_1, S$151",
        "1 pin(s) they held marked unused: U1.2",
    ]


def test_import_keeps_a_dangling_net_that_carries_source_copper() -> None:
    """A one-pin or no-pin net with source copper (or a plane) is kept:
    dropping it would lose the geometry the fixed-copper intake preserves."""
    design = _dangling_design()
    dropped, _ = pcb_epro.drop_dangling_nets(design, keep={"TRK", "S$151"})
    assert dropped == ["CN4_1"]
    assert {n["name"] for n in design.nets} == {"SIG", "TRK", "S$151"}
    assert {"net": "TRK", "refdes": "U1", "pin": "3"} in design.connections


def test_the_schematic_renders_on_the_imported_board(tiny_import, handler) -> None:
    """gr496856 — get(view='schematic') TypeError'd on taz15-r2: an
    imported part's named pins next to numeric ones made the pin sort
    compare int < str."""
    from precis_pcb import schematic

    target, ref = handler._read_target(tiny_import.slug)
    svg = schematic.render_schematic_svg(target.store.pcb_graph(ref.id))
    assert svg.startswith("<svg")
