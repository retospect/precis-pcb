"""A design that lives as files is worked on without a database.

``precis_pcb.design_ops`` loads a design from a
:class:`~precis_pcb.docstore.DocumentStore`, does one operation with the
name and the argument keys of ``put(kind='pcb', op=...)``, and writes it
back naming the revision it was read at. Placing, routing and checking run
in the offline kernel. No test here opens a database.

Also here: what the kernel has to read for a design from files to be the
board its database twin is: the ``planes`` section and the top-level
``profile`` of a batch, the fixed copper, and a generator whose expansion
the batch already holds.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

import precis_geom.pcb as pcb
from precis.errors import BadInput
from precis_pcb import design_ops, local
from precis_pcb.design_files import (
    Design,
    content_hash,
    design_from_batch,
    load_design,
    write_design,
)
from precis_pcb.docstore import (
    DirectoryStore,
    DocumentStore,
    MemoryStore,
    RevisionConflict,
)

SLUG = "ops"
AT = "2026-12-05T12:00:00+00:00"


def _board(*, placed: bool = True) -> pcb.Board:
    """Four layers, three resistors between VIN and GND."""
    b = pcb.Board(SLUG, stackup=4, outline=pcb.rect(30.0, 20.0, corner_mm=1.0))
    fp = b.footprint(
        pcb.Footprint(
            "CHIP-0603",
            [
                pcb.pad("1", "rect", -0.8, 0.0, w=0.9, h=1.0),
                pcb.pad("2", "rect", 0.8, 0.0, w=0.9, h=1.0),
            ],
        )
    )
    gnd = b.net("GND", current=0.1, cls="power", voltage=0.0)
    vin = b.net("VIN", current=0.01, cls="power", voltage=5.0)
    for i, (x, y) in enumerate(((6.0, 7.5), (14.0, 7.5), (22.0, 12.0)), 1):
        r = b.part(f"R{i}", value="330", footprint=fp, pins=["1", "2"])
        if placed:
            r.at(x, y)
        r["1"].etype("passive", fmax_hz=0.0, assume="resistor")
        r["2"].etype("passive", fmax_hz=0.0, assume="resistor")
        vin.tie(r["1"])
        gnd.tie(r["2"])
    return b


def _design(*, placed: bool = True) -> Design:
    return design_from_batch(SLUG, "Three resistors", _board(placed=placed).to_batch())


@pytest.fixture
def store() -> DocumentStore:
    documents = MemoryStore()
    write_design(documents, _design(), expect=None)
    return documents


def _run(store: DocumentStore, **args: Any) -> design_ops.Done:
    return design_ops.run(store, SLUG, args, at=AT)


def _rules(check: dict[str, Any]) -> list[str]:
    return sorted({str(f["rule"]) for f in check["findings"]})


# --- one operation, written back -------------------------------------------------


def test_a_move_is_a_new_revision_and_the_routes_are_then_stale(
    store: DocumentStore,
) -> None:
    routed = _run(store, op="route")
    assert routed.before == routed.after, "routing does not change the board"
    assert load_design(store, SLUG).stale() == []

    moved = _run(store, op="move", refdes="R3", x=21.0, rot=90)

    design = load_design(store, SLUG)
    assert moved.before == routed.after and moved.after == design.revision()
    assert moved.after != moved.before
    assert design.poses["R3"]["x"] == 21.0 and design.poses["R3"]["rot"] == 90.0
    assert design.poses["R3"]["y"] == 12.0
    assert design.stale() == ["routes.json"]
    assert design.log == [
        {"op": "route", "at": AT, "before": routed.before, "after": routed.after},
        {"op": "move", "at": AT, "before": moved.before, "after": moved.after},
    ]


def test_a_move_onto_another_part_is_refused_and_nothing_is_written(
    store: DocumentStore,
) -> None:
    before = load_design(store, SLUG)

    with pytest.raises(BadInput, match="courtyard_overlap: R2 with R1"):
        _run(store, op="move", refdes="R2", x=6.5)
    with pytest.raises(BadInput, match="not found"):
        _run(store, op="move", refdes="R9", x=1.0)
    with pytest.raises(BadInput, match="label_spot is a key of the part's row"):
        _run(store, op="move", refdes="R2", label_spot="top")
    with pytest.raises(BadInput, match="room_id names a feature by its database id"):
        _run(store, op="move", refdes="R2", room_id=7)
    with pytest.raises(BadInput, match="not an operation on design files"):
        _run(store, op="stackup", preset="4l")

    assert load_design(store, SLUG) == before


def test_several_moves_are_judged_as_one(store: DocumentStore) -> None:
    """R1 and R2 change places: each lands where the other stood, which is
    no conflict once both have moved."""
    _run(
        store,
        op="move",
        moves=[{"refdes": "R1", "x": 14.0}, {"refdes": "R2", "x": 6.0}],
    )
    poses = load_design(store, SLUG).poses
    assert (poses["R1"]["x"], poses["R2"]["x"]) == (14.0, 6.0)


def test_two_checks_of_one_revision_do_not_overwrite_each_other(
    store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check does not change the revision, so two that loaded the same
    design both expect the revision that is still there. The second is
    refused all the same: a document of the design was added meanwhile."""
    real = design_ops.apply

    def meanwhile(
        design: Design, args: dict[str, Any], *, at: str | None = None
    ) -> str:
        text = real(design, args, at=at)
        monkeypatch.setattr(design_ops, "apply", real)
        _run(store, op="check")  # somebody else's run, in between
        return text

    monkeypatch.setattr(design_ops, "apply", meanwhile)
    with pytest.raises(RevisionConflict, match=r"ops/checks/0001\.json"):
        _run(store, op="check")
    design = load_design(store, SLUG)
    assert len(design.checks) == 1
    assert [line["op"] for line in design.log] == ["check"]

    _run(store, op="check")
    design = load_design(store, SLUG)
    assert len(design.checks) == 2
    assert [line["op"] for line in design.log] == ["check", "check"]


def test_a_lock_and_a_side_are_of_the_pose(store: DocumentStore) -> None:
    _run(store, op="move", refdes="R1", fixed="xy", side="bottom")
    pose = load_design(store, SLUG).poses["R1"]
    assert pose["fixed"] == "xy" and pose["layer"] == "bottom"
    _run(store, op="move", refdes="R1", fixed=None)
    assert "fixed" not in load_design(store, SLUG).poses["R1"]


def test_a_design_changed_meanwhile_is_not_overwritten(
    store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = design_ops.apply

    def meanwhile(
        design: Design, args: dict[str, Any], *, at: str | None = None
    ) -> str:
        text = real(design, args, at=at)
        monkeypatch.setattr(design_ops, "apply", real)
        _run(store, op="move", refdes="R1", y=8.5)  # somebody else, in between
        return text

    monkeypatch.setattr(design_ops, "apply", meanwhile)
    with pytest.raises(RevisionConflict):
        _run(store, op="move", refdes="R3", x=21.0)

    design = load_design(store, SLUG)
    assert design.poses["R1"]["y"] == 8.5 and design.poses["R3"]["x"] == 22.0
    assert [line["op"] for line in design.log] == ["move"]


# --- planes, routing, checking ----------------------------------------------------


def test_a_plane_is_poured_by_the_next_route_and_the_check_judges_it(
    store: DocumentStore,
) -> None:
    _run(store, op="plane_net", layer="In1.Cu", net="GND")
    with pytest.raises(BadInput, match="already carries plane net 'GND'"):
        _run(store, op="plane_net", layer="In1.Cu", net="VIN")
    with pytest.raises(BadInput, match="not in this board's stackup"):
        _run(store, op="plane_net", layer="In9.Cu", net="GND")
    with pytest.raises(BadInput, match="net 'NOPE' not found"):
        _run(store, op="plane_net", layer="In2.Cu", net="NOPE")
    assert load_design(store, SLUG).board["planes"] == [
        {"layer": "In1.Cu", "net": "GND"}
    ]

    _run(store, op="route")

    design = load_design(store, SLUG)
    assert design.routes is not None and design.routes["for"] == design.revision()
    gnd = design.routes["routes"]["GND"]
    assert gnd["status"] == "realized" and gnd["note"].startswith("plane In1.Cu")
    assert design.routes["routes"]["VIN"]["status"] == "realized"
    assert [c for c in design.routes["copper"] if c["ctype"] == "via"]

    done = _run(store, op="check")

    design = load_design(store, SLUG)
    (check,) = design.checks
    assert check["run"] and check["scope"] == "full"
    assert check["for"] == design.revision() and check["at"] == AT
    assert check["routes"] == content_hash(design.routes_document())
    assert check["phase"] == "routed"
    assert [f for f in check["findings"] if f["severity"] == "error"] == []
    assert design.stale() == []
    assert done.text.startswith(f"# ops: check {check['run']}, phase routed")


def test_a_ripped_net_is_unrouted_to_the_check(store: DocumentStore) -> None:
    _run(store, op="route")
    routed = load_design(store, SLUG)
    assert [c for c in routed.routes["copper"] if c["net"] == "VIN"]
    _run(store, op="check")

    ripped = _run(store, op="rip", net="VIN")

    design = load_design(store, SLUG)
    assert ripped.before == ripped.after
    assert design.routes["routes"]["VIN"] == {"status": "unrouted", "note": None}
    assert [c for c in design.routes["copper"] if c["net"] == "VIN"] == []
    assert [c for c in design.routes["copper"] if c["net"] == "GND"]
    assert design.routes["last_route"]["ripped"] == 1
    # The first check judged other routes.
    assert design.stale() == [f"checks/{design.checks[0]['run']}"]
    with pytest.raises(BadInput, match="no route to rip"):
        _run(store, op="rip", net="VIN")

    _run(store, op="check")

    first, second = load_design(store, SLUG).checks
    assert "unrouted" not in _rules(first)
    assert "unrouted" in _rules(second) and second["phase"] == "routed"
    assert second["run"] != first["run"]
    assert load_design(store, SLUG).stale() == [f"checks/{first['run']}"]


def test_a_check_without_routes_says_so(store: DocumentStore) -> None:
    done = _run(store, op="check")
    (check,) = load_design(store, SLUG).checks
    assert check["routes"] is None and check["phase"] == "placed"
    assert "no routes of this revision" in done.text
    assert "unrouted" in _rules(check)


def test_place_gives_every_part_a_pose() -> None:
    documents = MemoryStore()
    write_design(documents, _design(placed=False), expect=None)
    assert load_design(documents, SLUG).poses == {}
    with pytest.raises(BadInput, match="needs every part placed"):
        design_ops.run(documents, SLUG, {"op": "route"}, at=AT)
    with pytest.raises(BadInput, match="runs the anneal"):
        design_ops.run(documents, SLUG, {"op": "place", "placer": "topo"}, at=AT)

    _run(documents, op="check", phase="netlist")
    assert load_design(documents, SLUG).checks[0]["phase"] == "netlist"

    done = design_ops.run(
        documents, SLUG, {"op": "place", "seed": 3, "iters": 400}, at=AT
    )

    design = load_design(documents, SLUG)
    assert done.after != done.before
    assert sorted(design.poses) == ["R1", "R2", "R3"]
    assert all({"x", "y", "rot"} <= set(pose) for pose in design.poses.values())
    assert design.last_place is not None
    assert design.last_place["placer"] == "anneal" and design.last_place["seed"] == 3
    design_ops.run(documents, SLUG, {"op": "route"}, at=AT)
    design = load_design(documents, SLUG)
    assert design.stale() == [f"checks/{design.checks[0]['run']}"]


# --- what the board is --------------------------------------------------------------


def test_phase_profile_and_class_rules(store: DocumentStore) -> None:
    _run(store, op="phase", phase="fab")
    assert load_design(store, SLUG).phase == "fab"
    _run(store, op="phase", phase=None)
    assert load_design(store, SLUG).phase is None
    with pytest.raises(BadInput, match="not recognized"):
        _run(store, op="phase", phase="shipped")

    _run(store, op="profile", profile="prototype")
    design = load_design(store, SLUG)
    assert design.board["profile"] == "prototype"
    kernel = local.authored(design_ops._kernel_batch(design)).design
    assert kernel.profile == "prototype"
    _run(store, op="profile", profile="prod")
    assert "profile" not in load_design(store, SLUG).board
    with pytest.raises(BadInput, match="not recognized"):
        _run(store, op="profile", profile="nope")

    _run(store, op="class_rules", name="power", rules={"clearance_mm": 0.25})
    assert load_design(store, SLUG).board["net_classes"]["power"] == {
        "clearance_mm": 0.25
    }
    with pytest.raises(BadInput, match="clearance rules refused"):
        _run(
            store,
            op="class_rules",
            name="power",
            rules={"clearance_by_layer": {"In9.Cu": {"clearance_mm": 0.3}}},
        )
    with pytest.raises(BadInput, match="does not route on"):
        _run(store, op="class_rules", name="power", rules={"layers": ["In9.Cu"]})


def test_the_board_row_keys_reach_the_kernel() -> None:
    design = _design()
    design.board_meta = {"process": "no-such-process"}
    batch = design_ops._kernel_batch(design)
    assert batch["meta"]["process"] == "no-such-process"
    assert batch["meta"]["slug"] == SLUG
    with pytest.raises(BadInput, match="cannot be built"):
        design_ops.apply(design, {"op": "profile", "profile": "prototype"})
    assert "profile" not in design.board, "a refused operation leaves the design"


# --- the kernel reads what the files say ----------------------------------------------


def test_the_kernel_reads_the_planes_section_and_the_profile() -> None:
    batch = _board().to_batch()
    assert local.authored(batch).design.planes == []
    assert local.authored(batch).design.profile == "prod"

    batch["planes"] = [{"net": "GND", "layer": "In1.Cu", "priority": 3}]
    batch["profile"] = "prototype"

    kernel = local.authored(batch).design
    assert kernel.profile == "prototype"
    assert [
        (p["layer"], p["net"], p["source"], p["priority"]) for p in kernel.planes
    ] == [("In1.Cu", "GND", "authored", 3)]
    routed = local.route(batch, placement=local.authored(batch))
    assert routed.nets["GND"]["note"].startswith("plane In1.Cu")


def test_fixed_copper_is_in_the_model_the_kernel_checks() -> None:
    batch = _board().to_batch()
    via = {
        "ctype": "via",
        "net": "GND",
        "x": 26.0,
        "y": 4.0,
        "dia_mm": 0.6,
        "drill_mm": 0.3,
        "span": ["F.Cu", "B.Cu"],
    }
    plain = local._model(local.authored(batch))
    with_via = local._model(local.authored({**batch, "fixed_copper": [via]}))
    assert plain["copper"] == []
    (row,) = with_via["copper"]
    assert row["fixed"] is True and (row["x"], row["y"]) == (26.0, 4.0)
    # Stored copper stands in for the copper of a result, before the fixed.
    track = {
        "ctype": "track",
        "layer": "F.Cu",
        "net": "VIN",
        "width_mm": 0.2,
        "segments": [[5.2, 7.5, 5.2, 3.0]],
    }
    stored = local._model(local.authored({**batch, "fixed_copper": [via]}), [track])
    assert [c["ctype"] for c in stored["copper"]] == ["track", "via"]


_RECIPE: dict[str, Any] = {
    "generators": [
        {"name": "ARR1", "generator": "ewod_pad_array", "params": {"grid": [3, 3]}}
    ],
    "features": [
        {
            "ftype": "outline",
            "geom": {"path": [[-30, -30], [30, -30], [30, 30], [-30, 30]]},
        }
    ],
}


def _stored_generator_batch() -> dict[str, Any]:
    """The recipe as a stored design gives it back: with the components of
    its expansion, and its fixed copper under its name."""
    expanded = local._expand_generators(_RECIPE)
    return {
        **copy.deepcopy(_RECIPE),
        "components": copy.deepcopy(expanded["components"]),
        "fixed_copper": [
            {**row, "generator_name": "ARR1"} for row in expanded["_fixed_copper"]
        ],
    }


def test_a_generator_is_one_board_from_the_recipe_and_from_what_was_stored() -> None:
    recipe = local._design(copy.deepcopy(_RECIPE), None)
    stored = local._design(_stored_generator_batch(), None)

    assert [i["refdes"] for i in recipe.graph["instances"]] == ["ARR1"]
    assert recipe.fixed_copper and recipe.measures and recipe.local_by_name
    assert "mask_open" in {f["ftype"] for f in recipe.features}
    assert [i["refdes"] for i in stored.graph["instances"]] == ["ARR1"]
    assert len(stored.fixed_copper) == len(recipe.fixed_copper)
    assert len(stored.features) == len(recipe.features)
    assert len(stored.measures) == len(recipe.measures)
    assert sorted(stored.local_by_name) == sorted(recipe.local_by_name)


def test_a_generated_part_is_not_moved_alone() -> None:
    batch = _stored_generator_batch()
    design = design_from_batch("gen", "An array", batch)
    design.fixed_copper = batch["fixed_copper"]
    with pytest.raises(BadInput, match="made by generator 'ARR1'"):
        design_ops.apply(design, {"op": "move", "refdes": "ARR1", "x": 1.0})


# --- the command -----------------------------------------------------------------


def test_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    documents = DirectoryStore(tmp_path, create=True)
    write_design(documents, _design(), expect=None)
    before = load_design(documents, SLUG).revision()

    status = design_ops.main(
        ["--root", str(tmp_path), SLUG, "move", "refdes=R3", "x=21", "rot=90"]
    )

    out = capsys.readouterr()
    design = load_design(documents, SLUG)
    assert status == 0 and out.err == ""
    assert design.poses["R3"]["x"] == 21.0 and design.poses["R3"]["rot"] == 90.0
    assert f"revision {before} -> {design.revision()}" in out.out
    assert [line["op"] for line in design.log] == ["move"]

    assert (
        design_ops.main(["--root", str(tmp_path), SLUG, "phase", "phase=routed"]) == 0
    )
    assert load_design(documents, SLUG).phase == "routed"
    assert design_ops.main(["--root", str(tmp_path), SLUG, "check"]) == 0
    assert "(unchanged)" in capsys.readouterr().out
    assert (tmp_path / SLUG / "checks" / "0001.json").is_file()

    assert (
        design_ops.main(["--root", str(tmp_path), SLUG, "move", "refdes=R2", "x=6.5"])
        == 1
    )
    assert "courtyard_overlap" in capsys.readouterr().err
    assert design_ops.main(["--root", str(tmp_path), "nope", "check"]) == 1
    assert capsys.readouterr().err.startswith("nope: ")
