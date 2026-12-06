"""The pcb-loop widen stage (gr515107): seeded DERIVED copper on a
power net is grown to its rules/floor target and the derived set is
rewritten wholesale through ``pcb_copper_replace``; signal nets and
already-wide rows are left alone, and the DRC bracket lands in the
report."""

from __future__ import annotations

import pytest

from tests.fixtures.pcb import pcb_loop
from tests.host_fixtures import set_routes

_DESIGN = {
    "components": [
        {
            "refdes": "U1",
            "label": "MCU",
            "x": 10.0,
            "y": 10.0,
            "pins": [{"name": "VDD"}, {"name": "GND"}, {"name": "SCL"}],
        },
        {
            "refdes": "R1",
            "label": "4.7k",
            "x": 15.0,
            "y": 10.0,
            "pins": [{"name": "1"}, {"name": "2"}],
        },
    ],
    "features": [
        {
            "ftype": "outline",
            "geom": {"path": [[0, 0], [40, 0], [40, 40], [0, 40], [0, 0]]},
        }
    ],
    "nets": [
        {"name": "GND", "class": "gnd"},
        {"name": "SIG", "class": "signal"},
    ],
    "connections": [
        {"net": "GND", "refdes": "U1", "pin": "GND"},
        {"net": "GND", "refdes": "R1", "pin": "2"},
        {"net": "SIG", "refdes": "U1", "pin": "SCL"},
        {"net": "SIG", "refdes": "R1", "pin": "1"},
    ],
}


def _seed(host, records, handler):
    slug = "widen-board"
    handler.put(id=slug, args=_DESIGN)
    ref = records.get_ref(kind="pcb", id=slug)
    assert ref is not None
    set_routes(
        host,
        slug,
        copper=[
            {
                "ctype": "track",
                "layer": layer,
                "net": net,
                "width_mm": 0.25,
                "segments": [{"shape": "line", "start": [x, y], "end": [x + 9, y]}],
            }
            for layer, net, x, y in (("F.Cu", "GND", 1, 1), ("B.Cu", "SIG", 2, 2))
        ]
        + [
            {
                "ctype": "via",
                "layer": "F.Cu",
                "net": "GND",
                "dia_mm": 0.45,
                "drill_mm": 0.3,
                "x": 5.0,
                "y": 5.0,
            }
        ],
    )
    return ref


def test_widen_grows_power_copper_and_rewrites(host, records, handler, design) -> None:
    ref = _seed(host, records, handler)
    out = pcb_loop._widen_power_copper(records, handler, ref)
    assert out["power_nets"] == ["GND"]
    assert out["changed"] == 2  # the GND track and the GND via
    gnd = out["per_net"]["GND"]
    assert gnd["tracks"] == 1 and gnd["vias"] == 1
    assert gnd["mm"] == pytest.approx(9.0)
    # the pre/post DRC bracket is in the report
    assert out["drc_pre"] is not None and out["drc_post"] is not None
    items = design(ref.slug).routes["copper"]
    tracks = {str(i["net"]): i for i in items if i["ctype"] == "track"}
    assert tracks["GND"]["width_mm"] >= pcb_loop._WIDEN_TRACK_FLOOR_MM
    # a signal net's copper is not the widen stage's business
    assert tracks["SIG"]["width_mm"] == pytest.approx(0.25)
    (via,) = [i for i in items if i["ctype"] == "via"]
    assert via["dia_mm"] == pytest.approx(pcb_loop._WIDEN_VIA_FLOOR_MM)
    # drill is not grown — the annular ring only ever gets bigger
    assert via["drill_mm"] == pytest.approx(0.3)


def test_widen_is_a_noop_when_copper_already_wide(
    host, records, handler, design
) -> None:
    ref = _seed(host, records, handler)
    before = design(ref.slug).head["n"]
    first = pcb_loop._widen_power_copper(records, handler, ref)
    assert first["changed"] == 2
    head = design(ref.slug).head
    assert head["n"] == before + 1 and head["op"] == "route"
    # second pass: nothing left under target — no rewrite, no DRC
    # bracket in the report.
    second = pcb_loop._widen_power_copper(records, handler, ref)
    assert second["changed"] == 0
    assert "drc_pre" not in second
    assert design(ref.slug).head == head
