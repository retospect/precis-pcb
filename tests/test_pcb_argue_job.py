"""Evidence and note writes for open PCB questions."""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis_pcb import argue
from precis_pcb import argument_evidence as pa


def _design(*, outline: bool = False) -> dict[str, Any]:
    args: dict[str, Any] = {
        "components": [
            {
                "refdes": r,
                "label": "resistor",
                "footprint": "local-R",
                "pins": [{"name": "1", "pad": "1"}, {"name": "2", "pad": "2"}],
            }
            for r in ("R1", "R2")
        ],
        "nets": [{"name": "SIG"}],
        "connections": [{"net": "SIG", "refdes": "R1", "pin": "1"}],
        "footprints": [
            {
                "name": "local-R",
                "pads": [
                    {
                        "number": "1",
                        "x": -0.5,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    },
                    {
                        "number": "2",
                        "x": 0.5,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    },
                ],
            }
        ],
    }
    if outline:
        args["features"] = [
            {
                "ftype": "outline",
                "geom": {"path": [[0, 0], [40, 0], [40, 20], [0, 20]]},
            }
        ]
    return args


def _document_seed(seed_board, records, slug="argue-board", *, outline=False):
    batch = _design(outline=outline)
    for part in batch["components"]:
        part.update(x={"R1": 10.0, "R2": 20.0}[part["refdes"]], y=10.0, rot=0)
    seed_board(slug, batch)
    return _ref(records, slug)


def _ref(store, slug):
    ref = store.get_ref(kind="pcb", id=slug)
    assert ref is not None
    return ref


# ── registration ──────────────────────────────────────────────────────


# ── _finding_touches ──────────────────────────────────────────────────


def _f(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        rule="clearance",
        severity="error",
        where="w",
        detail="d",
        objects=[],
        margin_mm=None,
        source="placement-drc",
    )
    base.update(kw)
    return base


def test_finding_touches_net_part_pin():
    f = _f(
        objects=(
            {"ctype": "track", "net": "HV_RAIL"},
            {"ctype": "pad", "refdes": "U1", "pin": "3", "net": "SIG"},
        )
    )
    assert pa._finding_touches(f, "net:HV_RAIL")
    assert pa._finding_touches(f, "U1")
    assert pa._finding_touches(f, "U1.3")
    assert not pa._finding_touches(f, "U1.4")
    assert not pa._finding_touches(f, "net:GND")
    assert not pa._finding_touches(f, "U2")


def test_finding_touches_feature_and_object_handles():
    edge = _f(rule="board_edge_clearance", where="board edge", detail="0.1mm short")
    assert pa._finding_touches(edge, "feature:outline")
    assert pa._finding_touches(edge, "outline:0")
    via = _f(objects=({"ctype": "via", "net": "GND", "x": 12.3, "y": 4.5},))
    assert pa._finding_touches(via, "via:12.3:4.5")
    assert not pa._finding_touches(via, "via:12.3:9.9")
    silk = _f(rule="silk_edge_clearance", objects=({"ctype": "silk", "refdes": "U7"},))
    assert pa._finding_touches(silk, "silk:F.SilkS:refdes:U7")


# ── _evidence ─────────────────────────────────────────────────────────


def test_evidence_quotes_findings_distances_and_measures():
    findings = [
        _f(
            rule="clearance",
            detail="copper clearance 0.02mm < JLC min 0.09mm",
            objects=({"ctype": "pad", "refdes": "R1", "pin": "2", "net": "SIG"},),
            margin_mm=-0.07,
        ),
        _f(rule="unrelated", objects=({"ctype": "track", "net": "OTHER"},)),
    ]
    graph = {
        "instances": [
            {"refdes": "R1", "x": 0.0, "y": 0.0},
            {"refdes": "R2", "x": 10.0, "y": 0.0},
        ],
        "nets": [],
    }
    verdicts = [
        {
            "metric": "separation",
            "over": "R1, R2",
            "verdict": "VIOLATED",
            "value": 10.0,
            "goal": 30.0,
            "reason": "keep apart",
        },
    ]
    ev = pa._evidence(
        ["R1", "R2"],
        [argue.Resolved("R1", "part", {}), argue.Resolved("R2", "part", {})],
        findings,
        graph,
        verdicts,
        ["machinery ran pads-only"],
    )
    text = "\n".join(ev)
    assert "pads-only" in text
    assert "clearance 0.02mm" in text
    assert "unrelated" not in text
    assert "R1<->R2: 10.000mm" in text
    assert "VIOLATED" in text


def test_evidence_whole_design_argument_gets_error_findings():
    findings = [
        _f(severity="error", rule="clearance", detail="0.02mm"),
        _f(severity="warn", rule="octilinear", detail="non-45deg"),
    ]
    ev = pa._evidence([], [], findings, {"instances": [], "nets": []}, [], [])
    text = "\n".join(ev)
    assert "clearance" in text
    assert "octilinear" not in text


# ── dispatch ──────────────────────────────────────────────────────────


# ── feature:outline on the Edge_Cuts group ────────────────────────────


def test_fab_svg_stamps_feature_outline_only_when_a_features_row(
    seed_board, handler, records
):
    ref = _document_seed(seed_board, records, outline=True)
    body = handler.get(id=ref.slug, view="svg", args={"level": "fab"}).body
    assert 'id="layer-Edge_Cuts"' in body
    assert (
        'id="layer-Edge_Cuts" class="layer" fill="#f0d000" data-handle="feature:outline"'
        in body
    )

    bare = _document_seed(seed_board, records, slug="argue-board-bare", outline=False)
    body = handler.get(id=bare.slug, view="svg", args={"level": "fab"}).body
    assert 'data-handle="feature:outline"' not in body


def test_note_and_argue_resolve_an_open_question(seed_board, handler, records, design):
    slug = _document_seed(seed_board, records).slug

    def evidence(name):
        return handler.get(id=slug, view="argue", args={"question": name}).body

    with pytest.raises(BadInput, match="no open question named 'unknown'"):
        evidence("unknown")
    handles = ["R1", "R2"]
    question = handler.put(
        id=slug,
        args={
            "op": "note",
            "kind": "question",
            "body": "How far apart on net:SIG?",
            "about": handles,
        },
    ).body
    text = evidence(question)
    assert "- R1 (part)" in text and "- net:SIG (net)" in text
    assert "R1<->R2: 10.000mm" in text
    answer = handler.put(
        id=slug,
        args={
            "op": "note",
            "kind": "answer",
            "body": "10 mm apart.",
            "re": question,
            "about": handles,
        },
    ).body
    notes = design(slug).notes
    assert [(n["name"], n["kind"], n["re"], n["about"]) for n in notes] == [
        (question, "question", None, handles),
        (answer, "answer", question, handles),
    ]
    assert [r["op"] for r in design(slug).log][-2:] == ["note", "note"]
    with pytest.raises(BadInput, match=question):
        evidence(question)
