"""``precis_geom.steps``, the build-step cache, at the pcb scale: a Board
step round-trips byte-identical, and a Board built with no tracer carries no
frame keys. The two tests and their fixture came from precis-mcp's
``tests/workspaces/test_steps.py``, which keeps the atomic and cad scales."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from precis_geom import pcb as pcbmod
from precis_geom import steps, trace
from precis_pcb.frames import Trace

pytestmark = pytest.mark.filterwarnings("ignore:steps:UserWarning")

#: The test module poses as ``/work`` user code for the user-frame walk.
_WORK_ROOT = Path(__file__).resolve().parent.parent

CALLS: list[str] = []


@pytest.fixture(autouse=True)
def cache(tmp_path: Path):
    """Every test gets its own host cache dir and a clean call log."""
    CALLS.clear()
    steps.configure(tmp_path / "cache")
    try:
        yield tmp_path / "cache"
    finally:
        steps.configure()


def _run(fn: Any, *a: Any) -> tuple[Any, dict[str, Any], trace.Tracer]:
    with trace.run(work_root=_WORK_ROOT) as tr:
        res = fn(*a)
        doc = tr.dump()
    return res, doc, tr


@steps.step
def board(n: int) -> Any:
    CALLS.append("board")
    b = pcbmod.Board("steps-demo", profile="demo", stackup=4)
    b.net_class("pwr", clearance_mm=0.3)
    b.role("3v3", voltage=3.3)
    fp = pcbmod.Footprint(
        "0603",
        [
            pcbmod.pad("1", "rect", -0.8, 0, w=0.9, h=0.9),
            pcbmod.pad("2", "rect", 0.8, 0, w=0.9, h=0.9),
        ],
    )
    vcc = b.net("VCC", cls="pwr", voltage=3.3)
    gnd = b.net("GND")
    for i in range(n):
        r = b.part(f"R{i + 1}", footprint=fp, value="10k", lcsc=f"C{1000 + i}")
        r["1"].tag("sig").must_terminate()
        r["1"].etype(
            "power_in", max_current_a=0.001, max_voltage_v=3.3, assume="3v3 via 10k"
        )
        r["2"].etype(
            "power_in", max_current_a=0.001, max_voltage_v=3.3, assume="gnd return"
        )
        vcc.tie(r["1"])
        gnd.tie(r["2"], note="return")
        r.at(5.0 * i, 2.0)
    u = b.part("U1", value="mcu", pin_swap_groups=[[1, 2]])
    u.pin(any_of=[1, 2, 3], name="BTN")
    u.pin_functions({"1": ["GPIO"], "2": ["GPIO", "ADC"]}, source="ds:da1~c2")
    b.outline(pcbmod.rect(30, 20))
    b.meta["note"] = "meta survives"
    return b


@steps.step
def board_plus(b: Any) -> Any:
    CALLS.append("board_plus")
    b2 = pcbmod.Board.from_batch(b.to_batch(), b.cache_state())
    b2.net("EXTRA")
    return b2


def board_run(n: int) -> Any:
    return board_plus(board(n))


def test_board_step_round_trips_byte_identical() -> None:
    fresh, _d, _ = _run(board_run, 3)
    assert CALLS == ["board", "board_plus"]
    CALLS.clear()
    hit, doc, _ = _run(board_run, 3)
    assert CALLS == []
    assert pcbmod.canonical_json(hit.to_batch()) == pcbmod.canonical_json(
        fresh.to_batch()
    )
    # not only the batch: the check (sites included) and the manifest
    assert hit.check().summary() == fresh.check().summary()
    assert json.dumps(hit.manifest(), sort_keys=True) == json.dumps(
        fresh.manifest(), sort_keys=True
    )
    # parts/nets keep makers that cite frames of THIS run
    tv = Trace(doc)
    for row in hit.to_batch()["components"]:
        assert tv.maker_frame(row["frame"]) is not None
    assert hit.slug == fresh.slug == "steps-demo"
    assert hit._parts["R1"].site == fresh._parts["R1"].site


def test_board_to_batch_without_a_tracer_is_unchanged() -> None:
    b = board(2)  # miss, no tracer: no frame keys in the batch
    assert all("frame" not in r for r in b.to_batch()["components"])
    again = board(2)
    assert pcbmod.canonical_json(again.to_batch()) == pcbmod.canonical_json(
        b.to_batch()
    )
