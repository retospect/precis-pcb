"""gr345859 — docs/backlog/pcb-missing-constraint-classes.md §F (ruled
2026-10-12): ``ewod_pad_array`` declares its five fabric invariants as
``pcb_measures`` rows at ``strength='invariant'``; ``view='measures'``
evaluates them, and a violated one refuses put/route through the
always-valid gate while ``hard`` keeps steering."""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis_pcb import eyes as pcb_eyes
from precis_pcb import generators
from precis_pcb.handler import PcbHandler
from precis_pcb.optimize import resolve_measures
from tests._pcb_outline import closed_outline
from tests.host_fixtures import edit_design

_6X6 = {"grid": [6, 6]}


def _seed(handler: PcbHandler, slug: str = "inv") -> None:
    handler.put(
        id=slug,
        args={
            # gr520794: place refuses an outline outside +x/+y — the
            # whole board shifted +100,+100 so the outline's minimum
            # corner lands on (0,0) (same 600mm span); the array's
            # anchor moves with the frame.
            "features": [closed_outline(0, 0, 600, 600)],
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": dict(_6X6, x=100, y=100),
                }
            ],
        },
    )


def _evaluated(handler, slug) -> dict[str, dict[str, Any]]:
    """view='measures''s own evaluation path -> rows keyed by metric."""
    target, ref = handler._read_target(slug)
    graph = target.store.pcb_graph(ref.id)
    measures = target.store.pcb_measures_list(ref.id)
    results = pcb_eyes.evaluate_measures(
        graph,
        measures,
        target.store.pcb_features_list(ref.id),
        fabric=target._measures_fabric(ref.id, measures),
    )
    return {r["metric"]: r for r in results}


def _measures(saved):
    return [
        *saved.board.get("measures", []),
        *(m for output in saved.generated.values() for m in output["measures"]),
    ]


def _via(saved):
    return next(row for row in saved.fixed_copper if row["ctype"] == "via")


def _electrode_pad(handler, slug, *, not_net: str) -> dict[str, Any]:
    """A real ARR1 pad whose pin's net is not ``not_net`` (so the via put
    on it is foreign-net and the same-net authored-drop exemption can't
    excuse it)."""
    target, ref = handler._read_target(slug)
    board = target.store.pcb_load(ref.id)["board"]
    layers = [str(layer["name"]) for layer in board["stackup"]]
    pads = [
        p
        for p in target._drc_pads(ref.id, layers)
        if str(p.get("refdes")) == "ARR1" and p.get("net") != not_net
    ]
    assert pads, "fixture must carry electrode pads"
    return pads[0]


def test_generator_declares_all_five_invariants(handler: PcbHandler, design) -> None:
    _seed(handler)
    by_metric = {m["metric"]: m for m in _measures(design("inv"))}
    assert set(generators.INVARIANT_METRICS) <= set(by_metric)
    for metric in generators.INVARIANT_METRICS:
        row = by_metric[metric]
        assert row["strength"] == "invariant"
        assert (row.get("meta") or {}).get("generator") == "ARR1"
        assert {"generator": "ARR1"} in (row.get("operands") or [])


def test_measures_view_lists_five_invariants_ok_with_values(
    handler: PcbHandler, design
) -> None:
    """The §F acceptance, half one: ewod-dogfood-6's view='measures' lists
    all five with an actual value and a verdict."""
    _seed(handler)
    body = handler.get(id="inv", view="measures").body
    for metric in generators.INVARIANT_METRICS:
        assert metric in body
    rows = _evaluated(handler, "inv")
    for metric in generators.INVARIANT_METRICS:
        assert rows[metric]["verdict"] == "ok", rows[metric]
        assert rows[metric]["value"] is not None
    params = next(
        g["params"] for g in design("inv").board["generators"] if g["name"] == "ARR1"
    )
    assert rows["hv_pitch_floor"]["value"] == pytest.approx(float(params["pitch"]))
    assert rows["via_per_electrode"]["value"] == 0


def test_same_params_reapply_keeps_exactly_one_set(handler: PcbHandler, design) -> None:
    _seed(handler)
    handler.put(
        id="inv",
        args={
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": dict(_6X6, x=100, y=100),
                }
            ]
        },
    )
    rows = _measures(design("inv"))
    assert len(rows) == 5  # no-op expansion inserts nothing twice


def test_changed_params_reapply_replaces_the_generator_measures(
    handler: PcbHandler, design
) -> None:
    _seed(handler)
    handler.put(
        id="inv",
        args={
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": {"grid": [4, 4], "x": 100, "y": 100},
                }
            ]
        },
    )
    rows = _measures(design("inv"))
    assert len(rows) == 5
    assert all((m.get("meta") or {}).get("generator") == "ARR1" for m in rows)


def test_via_moved_into_pad_violates_and_the_next_put_refuses(
    handler: PcbHandler, design
) -> None:
    """The §F acceptance, half two: a via inside a pad reads VIOLATED in
    view='measures' and the next put refuses naming the measure."""
    _seed(handler)
    with edit_design(handler.host, "inv") as saved:
        via = _via(saved)
        pad = _electrode_pad(handler, "inv", not_net=via["net"])
        via.update(x=pad["x"], y=pad["y"])

    rows = _evaluated(handler, "inv")
    assert rows["no_via_in_pad"]["verdict"] == "VIOLATED"
    assert rows["no_via_in_pad"]["value"] >= 1

    with pytest.raises(BadInput, match="invariant:no_via_in_pad"):
        handler.put(id="inv", args={"nets": [{"name": "ZZ", "class": "sig"}]})
    assert "ZZ" not in {n["name"] for n in design("inv").board["nets"]}


def test_missing_via_violates_via_per_electrode_and_refuses(
    handler: PcbHandler, design
) -> None:
    """A violation no GEOMETRIC rule sees (the free space left where a via
    was retired): proves the measure itself gates, not an aliased DRC
    finding."""
    _seed(handler)
    with edit_design(handler.host, "inv") as saved:
        saved.fixed_copper.remove(_via(saved))

    rows = _evaluated(handler, "inv")
    assert rows["via_per_electrode"]["verdict"] == "VIOLATED"
    assert rows["via_per_electrode"]["value"] == 1

    with pytest.raises(BadInput, match="invariant:via_per_electrode"):
        handler.put(id="inv", args={"nets": [{"name": "ZZ", "class": "sig"}]})
    assert "ZZ" not in {n["name"] for n in design("inv").board["nets"]}


def test_stub_stretched_past_class_length_refuses(handler: PcbHandler) -> None:
    _seed(handler)
    with edit_design(handler.host, "inv") as saved:
        stubs = [
            r
            for r in saved.fixed_copper
            if r["ctype"] == "track" and r["generator_name"] == "ARR1"
        ]
        assert stubs
        stubs[0]["segments"][0]["end"][0] += 1.0

    rows = _evaluated(handler, "inv")
    assert rows["stub_length_match"]["verdict"] == "VIOLATED"
    assert (
        rows["stub_length_match"]["value"] > 0.1
    )  # nominal is exact; +1mm lands ~0.85
    with pytest.raises(BadInput, match="invariant:stub_length_match"):
        handler.put(id="inv", args={"nets": [{"name": "ZZ", "class": "sig"}]})


def test_authored_invariant_strength_gates_too(handler: PcbHandler, design) -> None:
    """The strength is generic: an authored separation measure at
    'invariant' that is already violated refuses the put that adds it
    (the after-state carries the violation — an already-false invariant
    cannot be declared)."""
    _seed(handler)
    handler.put(
        id="inv",
        args={
            "footprints": [
                {
                    "name": "padp",
                    "pads": [
                        {
                            "pin": "1",
                            "shape": "rect",
                            "x": 0.0,
                            "y": 0.0,
                            "w": 1.0,
                            "h": 1.0,
                        }
                    ],
                }
            ],
            "components": [
                {
                    "refdes": "P1",
                    "label": "p",
                    "footprint": "padp",
                    "x": 300.0,
                    "y": 300.0,
                    "pins": [{"name": "1"}],
                },
                {
                    "refdes": "P2",
                    "label": "p",
                    "footprint": "padp",
                    "x": 310.0,
                    "y": 300.0,
                    "pins": [{"name": "1"}],
                },
            ],
        },
    )
    with pytest.raises(BadInput, match="invariant:separation"):
        handler.put(
            id="inv",
            args={
                "measures": [
                    {
                        "metric": "separation",
                        "operands": [{"instance": "P1"}, {"instance": "P2"}],
                        "goal": 2000.0,
                        "strength": "invariant",
                        "reason": "P1..P2 are ~10mm apart, far under 2000",
                    }
                ]
            },
        )
    # The refused put rolled back: only the five generator rows remain.
    assert len(_measures(design("inv"))) == 5


def test_invariant_strength_never_steers() -> None:
    """``hard`` keeps steering (resolve_measures emits it, priced ~40x);
    ``invariant`` resolves to nothing — it gates, it is never an anneal
    cost term."""
    inv = {
        "metric": "separation",
        "strength": "invariant",
        "operands": [{"instance": "U1"}, {"instance": "U2"}],
        "goal": 10.0,
    }
    assert resolve_measures([inv]) == ()
    hard = {**inv, "strength": "hard"}
    specs = resolve_measures([hard])
    assert len(specs) == 1 and specs[0].hard


def test_evaluator_is_pending_without_a_generator_binding() -> None:
    res = generators.evaluate_invariant(
        {"metric": "hv_pitch_floor", "operands": [{"generator": "GONE"}]},
        generators={},
        pads=[],
        copper=[],
        layers=[],
    )
    assert res is None


def test_hv_pitch_floor_evaluator() -> None:
    exp = generators.expand("ewod_pad_array", "G1", dict(_6X6))
    row = {"params": exp.canonical_params, "ledger": exp.ledger}
    res = generators.evaluate_invariant(
        {"metric": "hv_pitch_floor", "meta": {"generator": "G1"}},
        generators={"G1": row},
        pads=[],
        copper=[],
        layers=[],
    )
    assert res is not None and res["ok"]
    bad = generators.evaluate_invariant(
        {"metric": "hv_pitch_floor", "meta": {"generator": "G1"}},
        generators={
            "G1": {
                "params": {
                    **exp.canonical_params,
                    "pitch": float(exp.canonical_params["min_pitch"]) - 0.5,
                },
                "ledger": exp.ledger,
            }
        },
        pads=[],
        copper=[],
        layers=[],
    )
    assert bad is not None and not bad["ok"]


def test_pad_covers_plaza_evaluator() -> None:
    exp = generators.expand("ewod_pad_array", "G1", {"grid": [3, 3]})
    row = {"params": exp.canonical_params, "ledger": exp.ledger}
    # A pad's own real polygons do not cover the (1,1) plaza cell at (0,0).
    pads = [{**p, "refdes": "G1"} for p in exp.footprints[0]["pads"]]
    ok = generators.evaluate_invariant(
        {"metric": "pad_covers_plaza", "meta": {"generator": "G1"}},
        generators={"G1": row},
        pads=pads,
        copper=[],
        layers=["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
    )
    assert ok is not None and ok["ok"]
    # A fabricated pad polygon over the plaza's pitch-square violates.
    covering = pads + [
        {
            "refdes": "G1",
            "pin": "merged",
            "shape": "polygon",
            "poly": [[-1.2, -1.2], [1.2, -1.2], [1.2, 1.2], [-1.2, 1.2]],
            "layer": "F.Cu",
        }
    ]
    bad = generators.evaluate_invariant(
        {"metric": "pad_covers_plaza", "meta": {"generator": "G1"}},
        generators={"G1": row},
        pads=covering,
        copper=[],
        layers=["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
    )
    assert bad is not None and not bad["ok"] and bad["value"] == 1


def test_route_op_refuses_on_a_violated_invariant_board(handler: PcbHandler) -> None:
    """Routing is retired, so ``op='route'`` refuses before any gate runs —
    even where the board's violated invariant would have failed the old
    pre-route gate (gr515107)."""
    _seed(handler)
    with edit_design(handler.host, "inv") as saved:
        saved.fixed_copper.remove(_via(saved))

    with pytest.raises(BadInput, match="routing is retired"):
        handler.put(id="inv", args={"op": "route"})
