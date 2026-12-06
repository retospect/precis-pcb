"""pcb-stackup-regions Slice 2 — lock and region columns: put round-trips,
refusals, and the views that print them. Storage and views only; the placer
does not read the new columns (tests/test_pcb_optimize.py pins that)."""

from __future__ import annotations

from typing import Any

import pytest

from precis.dispatch import Hub
from precis.errors import BadInput
from precis_pcb import padplace
from precis_pcb.handler import PcbHandler


@pytest.fixture
def pcb(store):
    return PcbHandler(hub=Hub(store=store))


_BOARD: dict[str, Any] = {
    "footprints": [
        {
            "name": "asym",
            "pads": [{"pin": "1", "shape": "rect", "x": 1.0, "y": 0.0, "w": 1, "h": 1}],
        },
        {
            "name": "tht",
            "pads": [
                {
                    "pin": "1",
                    "shape": "circle",
                    "x": 0.0,
                    "y": 0.0,
                    "w": 1.6,
                    "h": 1.6,
                    "drill": 0.8,
                }
            ],
        },
    ],
    "components": [
        {
            "refdes": "U1",
            "label": "ic",
            "footprint": "asym",
            "x": 10.0,
            "y": 10.0,
            "pins": [{"name": "1"}],
        },
        {
            "refdes": "J1",
            "label": "hdr",
            "footprint": "tht",
            "x": 30.0,
            "y": 10.0,
            "pins": [{"name": "1"}],
        },
        {
            "refdes": "R1",
            "label": "r",
            "x": 50.0,
            "y": 10.0,
            "max_travel_mm": 2.5,
            "pins": [{"name": "1"}],
        },
    ],
    "nets": [{"name": "N1", "class": "signal"}],
    "connections": [
        {"net": "N1", "refdes": "U1", "pin": "1"},
        {"net": "N1", "refdes": "J1", "pin": "1"},
    ],
}


def _inst(store, slug: str, refdes: str) -> dict[str, Any]:
    ref = store.get_ref(kind="pcb", id=slug)
    assert ref is not None
    return next(
        i for i in store.pcb_graph(ref.id)["instances"] if i["refdes"] == refdes
    )


def _instance(design, slug, refdes):
    return next(c for c in design(slug).batch()["components"] if c["refdes"] == refdes)


def _col(store, slug: str, refdes: str, col: str) -> Any:
    ref = store.get_ref(kind="pcb", id=slug)
    with store.pool.connection() as conn:
        return conn.execute(
            f"SELECT {col} FROM pcb_instances WHERE ref_id = %s AND refdes = %s",
            (ref.id, refdes),
        ).fetchone()[0]


def _move(pcb, slug: str, refdes: str = "U1", **kw: Any):
    return pcb.put(id=slug, args={"op": "move", "refdes": refdes, **kw})


def _board(pcb, slug: str) -> None:
    pcb.put(id=slug, args=_BOARD)


def test_authored_leash_lands_in_the_column_not_meta(pcb, store):
    _board(pcb, "lk-insert")
    assert _col(store, "lk-insert", "R1", "max_travel_mm") == 2.5
    assert "max_travel_mm" not in _col(store, "lk-insert", "R1", "meta")
    assert _inst(store, "lk-insert", "R1")["max_travel_mm"] == 2.5


def test_lock_free_graph_has_no_lock_keys(handler, design):
    _board(handler, "lk-free")
    inst = _instance(design, "lk-free", "U1")
    assert not {"max_travel_mm", "fixed_side", "group_fixed", "room_id"} & inst.keys()


def test_pose_move_still_applies_the_lock_columns(handler, design):
    _board(handler, "lk-pose")
    _move(handler, "lk-pose", x=12.0, y=10.0, max_travel_mm=0.75, group_fixed=True)
    inst = _instance(design, "lk-pose", "U1")
    assert (inst["x"], inst["max_travel_mm"], inst["group_fixed"]) == (12.0, 0.75, True)


def test_side_bottom_flips_layer_and_mirrors_pads(handler, design):
    _board(handler, "lk-side")
    fp = {"x": 1.0, "y": 0.0, "w": 1.0, "h": 1.0, "shape": "rect", "pin": "1"}

    def pad_x() -> float:
        placed, _ = padplace.place_footprint_pads(
            [fp], _instance(design, "lk-side", "U1"), layers=["F.Cu", "B.Cu"]
        )
        return placed[0]["x"]

    assert pad_x() == pytest.approx(11.0)
    _move(handler, "lk-side", side="bottom")
    assert _instance(design, "lk-side", "U1").get("layer") == "bottom"
    assert pad_x() == pytest.approx(9.0)  # mirrored about the part origin
    _move(handler, "lk-side", side="top")
    assert pad_x() == pytest.approx(11.0)


@pytest.mark.parametrize("bad", ["left", "BOTTOM", None, 1])
def test_bad_side_refused(handler, bad):
    _board(handler, "lk-bad-side")
    with pytest.raises(BadInput, match=r"pcb: side must be 'top' or 'bottom'"):
        _move(handler, "lk-bad-side", side=bad)


def test_negative_leash_refused(handler):
    _board(handler, "lk-neg")
    with pytest.raises(BadInput, match="max_travel_mm"):
        _move(handler, "lk-neg", max_travel_mm=-0.1)


@pytest.mark.parametrize("key", ["fixed_side", "group_fixed"])
@pytest.mark.parametrize("bad", ["true", 1, 0, "yes"])
def test_non_boolean_lock_refused(handler, key, bad):
    _board(handler, "lk-nonbool")
    with pytest.raises(BadInput, match=f"{key} must be a boolean"):
        _move(handler, "lk-nonbool", **{key: bad})


def test_side_refused_on_a_through_hole_part(handler, design):
    _board(handler, "lk-tht")
    with pytest.raises(BadInput, match="J1 is a through-hole part"):
        _move(handler, "lk-tht", "J1", side="bottom")
    assert _instance(design, "lk-tht", "J1").get("layer") == "top"


def test_side_flip_refused_while_side_locked_unless_unlocked_in_the_call(
    handler, design
):
    _board(handler, "lk-locked")
    _move(handler, "lk-locked", fixed_side=True)
    with pytest.raises(
        BadInput,
        match=r"pcb: U1 is side-locked \(fixed_side=true\); pass fixed_side=false "
        r"to unlock it",
    ):
        _move(handler, "lk-locked", side="bottom")
    assert _instance(design, "lk-locked", "U1").get("layer") == "top"
    # same side is a no-op, not a refusal
    _move(handler, "lk-locked", side="top")
    # unlock and flip in one call
    _move(handler, "lk-locked", side="bottom", fixed_side=False)
    inst = _instance(design, "lk-locked", "U1")
    assert inst["layer"] == "bottom" and "fixed_side" not in inst


def test_move_needs_something(handler):
    _board(handler, "lk-empty")
    with pytest.raises(BadInput, match="side / fixed_side / group_fixed / room_id"):
        _move(handler, "lk-empty")


def test_toc_and_placement_view_print_side_and_lock(handler):
    _board(handler, "lk-view")
    free = handler.get(id="lk-view", view="placement").body
    assert "free" in free and "leash 2.5 mm" in free and "locked" not in free
    _move(
        handler, "lk-view", fixed="xy", fixed_side=True, group_fixed=True, side="bottom"
    )
    body = handler.get(id="lk-view", view="placement").body
    row = next(line for line in body.splitlines() if "U1" in line)
    assert "bottom" in row and "locked" in row
    assert "side-locked" in row and "group-fixed" in row
    toc = handler.get(id="lk-view").body
    assert "side-locked" in toc and "leash 2.5 mm" in toc


def test_toc_of_a_lock_free_board_has_no_lock_columns(handler):
    # R1 carries a leash in _BOARD; build the board without it
    plain = {
        **_BOARD,
        "components": [
            {k: v for k, v in c.items() if k != "max_travel_mm"}
            for c in _BOARD["components"]
        ],
    }
    handler.put(id="lk-plain2", args=plain)
    toc = handler.get(id="lk-plain2").body
    assert "flags" not in toc


@pytest.mark.db_only(
    reason="derived plane replacement by net has no document writeback"
)
def test_plane_priority_and_region_round_trip(pcb, store):
    _board(pcb, "lk-plane")
    ref = store.get_ref(kind="pcb", id="lk-plane")
    board_id = int(store.pcb_graph(ref.id)["board"]["board_id"])
    pcb.put(id="lk-plane", args={"op": "plane_net", "layer": "In1.Cu", "net": "N1"})
    row = store.pcb_planes_list(ref.id)[0]
    assert (row["region"], row["priority"]) == (None, 0)
    assert "whole board" in pcb.get(id="lk-plane", view="planes").body

    pcb.put(
        id="lk-plane",
        args={"op": "plane_net", "layer": "In1.Cu", "net": "N1", "priority": 3},
    )
    assert store.pcb_planes_list(ref.id)[0]["priority"] == 3
    # an omitted priority leaves the stored one alone
    pcb.put(id="lk-plane", args={"op": "plane_net", "layer": "In1.Cu", "net": "N1"})
    assert store.pcb_planes_list(ref.id)[0]["priority"] == 3
    with pytest.raises(BadInput, match="priority must be an integer"):
        pcb.put(
            id="lk-plane",
            args={"op": "plane_net", "layer": "In1.Cu", "net": "N1", "priority": "hi"},
        )
    assert "3" in pcb.get(id="lk-plane", view="planes").body

    # derived write-back carries region / priority when the spec is a dict
    poly = [[0, 0], [5, 0], [5, 5]]
    store.pcb_planes_replace_derived(
        ref.id,
        board_id,
        {"N1": {"layer": "B.Cu", "region": poly, "priority": 2}},
    )
    derived = next(r for r in store.pcb_planes_list(ref.id) if r["layer"] == "B.Cu")
    assert (derived["region"], derived["priority"]) == (poly, 2)
    assert "polygon 3 pts" in pcb.get(id="lk-plane", view="planes").body
    # the plain str form still means whole board / priority 0
    store.pcb_planes_replace_derived(ref.id, board_id, {"N1": "B.Cu"})
    derived = next(r for r in store.pcb_planes_list(ref.id) if r["layer"] == "B.Cu")
    assert (derived["region"], derived["priority"]) == (None, 0)


def test_side_flip_onto_an_occupied_spot_is_refused(handler, design):
    batch = {
        "components": [
            {"refdes": "A", "label": "ic", "x": 0.0, "y": 0.0, "pins": [{"name": "1"}]},
            {
                "refdes": "B",
                "label": "ic",
                "x": 0.0,
                "y": 0.0,
                "layer": "bottom",
                "pins": [{"name": "1"}],
            },
        ],
    }
    handler.put(id="lk-occupied", args=batch)
    with pytest.raises(BadInput, match="courtyard_overlap with B"):
        _move(handler, "lk-occupied", "A", side="bottom")
    assert _instance(design, "lk-occupied", "A").get("layer") == "top"
    # with a pose onto a free spot the flip is legal
    _move(handler, "lk-occupied", "A", side="bottom", x=40.0, y=40.0)
    assert _instance(design, "lk-occupied", "A").get("layer") == "bottom"
    # and moving it back onto the occupied spot is refused on the new layer
    with pytest.raises(BadInput, match="courtyard_overlap with B"):
        _move(handler, "lk-occupied", "A", x=0.0, y=0.0)


def test_side_refused_on_a_grouped_part(handler, design):
    batch = {
        "components": [
            {
                "refdes": "J1",
                "label": "h",
                "x": 0.0,
                "y": 0.0,
                "pins": [{"name": "1"}],
                "group": "pair",
                "group_offset": {"x": 0.0, "y": 0.0, "rot": 0.0},
            },
        ],
    }
    handler.put(id="lk-group", args=batch)
    with pytest.raises(BadInput, match="group side flip is not supported yet"):
        _move(handler, "lk-group", "J1", side="bottom")
    assert _instance(design, "lk-group", "J1").get("layer") == "top"


@pytest.mark.parametrize("bad", [-1, "abc", True, float("inf")])
def test_component_put_validates_max_travel(handler, bad):
    comp = {"refdes": "A", "label": "ic", "pins": [{"name": "1"}], "max_travel_mm": bad}
    with pytest.raises(BadInput, match="max_travel_mm"):
        handler.put(id="lk-put-leash", args={"components": [comp]})


def test_component_put_accepts_null_leash(handler, design):
    comp = {
        "refdes": "A",
        "label": "ic",
        "pins": [{"name": "1"}],
        "max_travel_mm": None,
    }
    handler.put(id="lk-put-null", args={"components": [comp]})
    assert _instance(design, "lk-put-null", "A").get("max_travel_mm") is None
