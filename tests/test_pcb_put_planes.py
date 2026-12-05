"""A batch put takes the ``planes`` section.

``board_script.board_batch`` gives a stored design as a batch, plane
assignments included, and ``Board.to_batch()`` gives the ones a script
declares with ``plane_assignment``. Until this change the put read every
section of such a batch but ``planes``: a design read back and put again
lost its plane assignments unless each went through ``op='plane_net'``.

The section goes through the checks ``op='plane_net'`` makes, in the
transaction of the put: a plane the board cannot carry refuses the whole
put.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from precis.dispatch import Hub
from precis.errors import BadInput
from precis_geom import trace
from precis_geom.pcb import write_manifest
from precis_pcb.board_script import board_batch
from precis_pcb.handler import PcbHandler
from precis_pcb.workspace import run_batch
from tests.workspaces._script import load_script

from .test_pcb_declared_pins import _mini_design

pytestmark = pytest.mark.db

_REGION = [[0.0, 0.0], [5.0, 0.0], [5.0, 5.0], [0.0, 5.0]]


@pytest.fixture
def pcb(store: Any) -> PcbHandler:
    return PcbHandler(hub=Hub(store=store))


def _ref_id(store: Any, slug: str) -> int:
    return int(store.get_ref(kind="pcb", id=slug).id)


def _planed(pcb: PcbHandler, store: Any, slug: str) -> int:
    """A design with an authored plane (with a priority) and one a route
    run derived (with a region)."""
    pcb.put(id=slug, args=_mini_design())
    ref_id = _ref_id(store, slug)
    pcb.put(
        id=slug,
        args={"op": "plane_net", "layer": "In1.Cu", "net": "GND", "priority": 7},
    )
    board_id = store.pcb_ensure_board(ref_id)
    store.pcb_planes_replace_derived(
        ref_id, board_id, {"VDD": {"layer": "In2.Cu", "region": _REGION, "priority": 3}}
    )
    return ref_id


def test_a_batch_read_back_and_put_again_keeps_its_plane_assignments(
    pcb: PcbHandler, store: Any
) -> None:
    ref_id = _planed(pcb, store, "pp-src")
    stored = store.pcb_planes_list(ref_id)
    assert stored == [
        {
            "layer": "In1.Cu",
            "net": "GND",
            "region_hint": None,
            "source": "authored",
            "region": None,
            "priority": 7,
        },
        {
            "layer": "In2.Cu",
            "net": "VDD",
            "region_hint": None,
            "source": "derived",
            "region": _REGION,
            "priority": 3,
        },
    ]
    batch = board_batch(store, "pp-src")[0]
    assert len(batch["planes"]) == 2

    out = pcb.put(id="pp-copy", args=batch)

    assert "+2 plane(s)" in out.body
    assert store.pcb_planes_list(_ref_id(store, "pp-copy")) == stored
    # The same batch again changes nothing.
    pcb.put(id="pp-copy", args=batch)
    assert store.pcb_planes_list(_ref_id(store, "pp-copy")) == stored
    assert board_batch(store, "pp-copy")[0]["planes"] == batch["planes"]


def test_a_plane_of_a_script_is_an_instruction(pcb: PcbHandler, store: Any) -> None:
    """``{net, layer}`` with no ``source`` is what ``Board.plane_assignment``
    emits: stored as authored, as ``op='plane_net'`` stores it."""
    batch = {**_mini_design(), "planes": [{"net": "GND", "layer": "In1.Cu"}]}
    pcb.put(id="pp-script", args=batch)
    assert store.pcb_planes_list(_ref_id(store, "pp-script")) == [
        {
            "layer": "In1.Cu",
            "net": "GND",
            "region_hint": None,
            "source": "authored",
            "region": None,
            "priority": 0,
        }
    ]


def test_a_derived_plane_never_replaces_an_instruction(
    pcb: PcbHandler, store: Any
) -> None:
    pcb.put(id="pp-keep", args=_mini_design())
    pcb.put(id="pp-keep", args={"op": "plane_net", "layer": "In1.Cu", "net": "GND"})
    ref_id = _ref_id(store, "pp-keep")
    before = store.pcb_planes_list(ref_id)

    pcb.put(
        id="pp-keep",
        args={
            **_mini_design(),
            "planes": [
                {"net": "GND", "layer": "In1.Cu", "source": "derived", "priority": 9}
            ],
        },
    )

    assert store.pcb_planes_list(ref_id) == before
    assert before[0]["source"] == "authored" and before[0]["priority"] == 0


@pytest.mark.parametrize(
    ("planes", "says"),
    [
        ([{"net": "NOPE", "layer": "In1.Cu"}], "no net 'NOPE'"),
        ([{"net": "GND", "layer": "In9.Cu"}], "not in this board's stackup"),
        (
            [{"net": "GND", "layer": "In1.Cu"}, {"net": "VDD", "layer": "In1.Cu"}],
            "one sheet of copper",
        ),
        ([{"net": "NOPE", "layer": "In1.Cu", "source": "derived"}], "no net 'NOPE'"),
        ([{"net": "GND", "layer": "In9.Cu", "source": "derived"}], "stackup"),
        ([{"net": "GND", "layer": "In1.Cu", "source": "guess"}], "neither"),
        ("GND on In1.Cu", "must be a list"),
        (["GND"], "must be an object"),
        ([{"net": "GND"}], "needs a net name and a layer name"),
        ([{"net": "GND", "layer": "In1.Cu", "width": 1}], "does not take"),
        ([{"net": "GND", "layer": "In1.Cu", "priority": "high"}], "must be an integer"),
    ],
)
def test_a_plane_the_board_cannot_carry_refuses_the_whole_put(
    pcb: PcbHandler, store: Any, planes: Any, says: str
) -> None:
    with pytest.raises(BadInput, match=says):
        pcb.put(id="pp-bad", args={**_mini_design(), "planes": planes})
    assert store.get_ref(kind="pcb", id="pp-bad") is None, "nothing was stored"


def test_a_refused_plane_leaves_a_stored_design_as_it_was(
    pcb: PcbHandler, store: Any
) -> None:
    ref_id = _planed(pcb, store, "pp-still")
    before = (store.pcb_planes_list(ref_id), store.pcb_design_revision(ref_id))
    with pytest.raises(BadInput, match="no net 'NOPE'"):
        pcb.put(
            id="pp-still",
            args={
                "nets": [{"name": "EXTRA"}],
                "planes": [
                    {"net": "EXTRA", "layer": "B.Cu"},
                    {"net": "NOPE", "layer": "F.Cu"},
                ],
            },
        )
    assert (store.pcb_planes_list(ref_id), store.pcb_design_revision(ref_id)) == before


def test_a_finished_run_brings_its_plane_assignments(
    pcb: PcbHandler, store: Any, tmp_path: Path
) -> None:
    """The run import refused a board with plane assignments while the put
    could not store them. An empty section is dropped, so the digest that
    recognises a run imported earlier does not change."""
    out = tmp_path / "out"
    mod = load_script(
        tmp_path,
        """\
from precis_geom.pcb import Board

def build(planes=True):
    board = Board("run-planes")
    board.part("U1", pins=["1"])
    gnd = board.net("GND")
    if planes:
        board.plane_assignment(gnd, "In1.Cu")
    return board
""",
    )
    with trace.run(work_root=tmp_path):
        write_manifest(mod.build(), out)
    files = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}
    assert json.loads(files["manifest.json"])["board"]["planes"] == [
        {"net": "GND", "layer": "In1.Cu"}
    ]

    pcb.put(id="run-planes", args={"run": files})

    assert [
        (p["layer"], p["net"], p["source"])
        for p in store.pcb_planes_list(_ref_id(store, "run-planes"))
    ] == [("In1.Cu", "GND", "authored")]

    bare = json.loads(files["manifest.json"])
    bare["board"]["planes"] = []
    assert "planes" not in run_batch({**files, "manifest.json": json.dumps(bare)})


def test_the_put_action_of_the_plugin_declares_planes() -> None:
    from precis_pcb import mcpd

    kind = next(
        member
        for _, member in inspect.getmembers(mcpd, inspect.isclass)
        if member.__module__ == mcpd.__name__ and hasattr(member, "put")
    )
    put = inspect.signature(kind.put)
    assert "planes" in put.parameters
    assert "planes:" in (kind.put.__doc__ or "")
