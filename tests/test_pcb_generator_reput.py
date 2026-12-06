"""gr481705 — a stale-``ewod_pad_array`` re-put through the JUDGED
``PcbHandler.put`` surface must not reset a placed generator-owned
instance to the expansion's emitted seed pose, and a seed that IS taken
is legalised before the always-valid gate sees it.

The fixture board ``ewod-dogfood-6-escape-regression`` stores ARR1 at an
old ``ewod_pad_array`` version with ``ARR1_SINK_0`` already placed
(moved off-centroid and rotated by the placer). Re-putting the same
generators entry — the refresh the stale-route guard's own ``next``
hints at — used to retire the sink and re-insert it at the emitted
centroid seed, a pose the always-valid gate refuses: the centroid lands
sink pads on the array's own plaza vias (14 ``invariant:no_via_in_pad``
hits). Two halves landed: the re-apply carries each generator-owned
instance's stored pose forward onto the re-emitted component, and a pose
that IS seeded (fresh apply, ``regenerate``, or a new secondary) is
legalised before the judge runs — slid by the placer's own
``legalize_start`` where a lattice-reachable legal pose exists, else
left UNPLACED for ``op='place'`` to own (pcb-global-plan-router slice
5b — the part-agnostic expansion cannot compute a legal seed from
footprint geometry it never sees, and on a dense via field the legal
islands are sub-lattice thin). Version 10 then moved the seed itself
off the vias: it centres on the share's via box, which on this board is
a legal pose with no legalising at all.
"""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis_pcb import generators as pcb_generators
from tests.host_fixtures import edit_design


def _pose(saved, refdes):
    pose = saved.poses[refdes]
    return tuple(pose[key] for key in ("x", "y", "rot", "layer"))


def _params(saved):
    return next(g["params"] for g in saved.board["generators"] if g["name"] == "ARR1")


def _reput(handler, saved):
    handler.put(
        id=saved.slug,
        args={
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": _params(saved),
                }
            ]
        },
    )


def test_stale_generators_reput_through_judged_put(handler, design, stale_ewod) -> None:
    """The headline: the re-put succeeds (14 no_via_in_pad hits used to
    refuse it) AND the placed sink keeps its stored pose — neither the
    seed's centroid nor its rot is re-asserted, and the stored row lands
    at the current code version."""
    stored = design(stale_ewod).generated["ARR1"]
    current = pcb_generators.VERSIONS["ewod_pad_array"]
    assert int(stored["version"]) < current  # the fixture itself is stale
    pose_before = _pose(design(stale_ewod), "ARR1_SINK_0")
    seed = pcb_generators.expand("ewod_pad_array", "ARR1", _params(design(stale_ewod)))
    emitted = {c["refdes"]: c for c in seed.components}["ARR1_SINK_0"]
    assert (emitted["x"], emitted["y"], emitted.get("rot", 0.0)) != pose_before[:3]

    _reput(handler, design(stale_ewod))

    rows = design(stale_ewod).generated
    assert int(rows["ARR1"]["version"]) == current
    assert _pose(design(stale_ewod), "ARR1_SINK_0") == pose_before


def test_regenerate_reput_seeds_the_sink_clear_of_the_vias(
    handler, design, stale_ewod
) -> None:
    """``regenerate`` is the documented explicit reset — "retires the
    whole expansion, placement and routing with it" — so it must NOT
    carry the stored pose forward; the sink takes the emitted seed.

    The gripe's geometry: up to version 9 that seed was the share's
    electrode centroid (-0.18, -0.18), and the 3x3 plaza lattice puts the
    via field's centre at (+0.76, +0.76), so the HV507's left/right pad
    columns (±8.5mm from its centre) landed on the outer via column (via
    box ±7.12mm + 0.225mm radius about its own centre) — 14
    ``invariant:no_via_in_pad`` hits, and slice 5b could only UNPLACE the
    sink. Version 10 seeds on the via box's midpoint, which clears every
    via by ~0.16mm per side, so the put lands with the sink PLACED at the
    seed itself, not slid and not unplaced."""
    params = dict(_params(design(stale_ewod)))
    seed = {
        c["refdes"]: c
        for c in pcb_generators.expand("ewod_pad_array", "ARR1", params).components
    }["ARR1_SINK_0"]

    handler.put(
        id=stale_ewod,
        args={
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": params,
                    "regenerate": True,
                }
            ]
        },
    )

    assert _pose(design(stale_ewod), "ARR1_SINK_0")[:3] == (seed["x"], seed["y"], 0.0)
    rows = design(stale_ewod).generated
    assert int(rows["ARR1"]["version"]) == pcb_generators.VERSIONS["ewod_pad_array"]
    target, ref = handler._read_target(stale_ewod)
    bad = [
        f
        for f in target._validity_findings(ref.id)
        if f.severity == "error"
        and (f.rule == "invariant:no_via_in_pad" or "ARR1_SINK_0" in f.where)
    ]
    assert bad == []


def test_locked_seed_with_no_legal_pose_still_refuses(
    handler, design, stale_ewod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 5b legalises seeds; it never disarms the gate. A sink pinned
    (``sink_grid.fixed='both'`` — a caller asserting the pose is a
    mechanical constraint) at a pose over the vias cannot be slid off
    them, so the put still refuses with ``invariant:no_via_in_pad``. The
    version-10 seed is legal on this board, so the expansion is wrapped to
    emit the sink at the field's centre instead, where the HV507's pad
    columns at x=±8.5mm overlap the outer via column at x=7.875mm."""
    params = dict(_params(design(stale_ewod)))
    params["sink_grid"] = {**params["sink_grid"], "fixed": "both"}
    expand = pcb_generators.expand

    def centred(gtype: str, gname: str, p: dict[str, Any]) -> Any:
        exp = expand(gtype, gname, p)
        for c in exp.components:
            if c["refdes"] == "ARR1_SINK_0":
                c["x"], c["y"] = 0.0, 0.0
        return exp

    monkeypatch.setattr(pcb_generators, "expand", centred)
    with pytest.raises(BadInput, match="invariant:no_via_in_pad"):
        handler.put(
            id=stale_ewod,
            args={
                "generators": [
                    {
                        "name": "ARR1",
                        "generator": "ewod_pad_array",
                        "params": params,
                        "regenerate": True,
                    }
                ]
            },
        )
    # Rolled back wholesale: the stored row still sits at the old version.
    rows = design(stale_ewod).generated
    assert int(rows["ARR1"]["version"]) < pcb_generators.VERSIONS["ewod_pad_array"]


def test_no_via_in_pad_still_refuses_a_genuinely_bad_board(
    handler, design, stale_ewod
) -> None:
    """Companion to the fix: the same judged surface must still refuse
    when the violation is real. The re-put lands the v6 expansion's
    invariant measures; a foreign-net via then moved onto an electrode
    pad (out of band — the gate on the NEXT put is what is exercised)
    leaves the board's declared ``no_via_in_pad`` violated."""
    _reput(handler, design(stale_ewod))  # now carries the invariant measures
    target, ref = handler._read_target(stale_ewod)
    layers = [
        layer["name"] for layer in target.store.pcb_graph(ref.id)["board"]["stackup"]
    ]
    with edit_design(handler.host, stale_ewod) as saved:
        via = next(r for r in saved.fixed_copper if r["ctype"] == "via")
        pad = next(
            p
            for p in target._drc_pads(ref.id, layers)
            if p.get("refdes") == "ARR1" and p.get("net") != via["net"]
        )
        via.update(x=pad["x"], y=pad["y"])
    with pytest.raises(BadInput, match="invariant:no_via_in_pad"):
        handler.put(id=stale_ewod, args={"nets": [{"name": "ZZ", "class": "sig"}]})
    assert "ZZ" not in {n["name"] for n in design(stale_ewod).board["nets"]}
