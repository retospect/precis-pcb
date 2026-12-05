"""``precis_geom.out.run`` with a Board: the host-run writer emits the
``kind='pcb'`` manifest, and the se rows refuse to mix with a declared board.
The test came from precis-mcp's ``tests/test_dev_loop_scratch.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from precis.structure import Scene, apply_ops
from precis.structure.cell import Cell
from precis_geom import out, trace_schema


def _strip_scene() -> Scene:
    """A 4-carbon strip in a big non-periodic box — the shape of the
    ``two_blocks`` fixture's block ``p``."""
    scene = Scene(cell=Cell.from_lengths_angles(30, 30, 30, pbc=(False, False, False)))
    apply_ops(
        scene,
        [
            {"op": "add_atom", "element": "C", "cart": [float(1.3 * i), 0.0, 0.0]}
            for i in range(4)
        ]
        + [
            {"op": "add_bond", "i": f"aC{i}", "j": f"aC{i + 1}", "order": 1.0}
            for i in range(1, 4)
        ],
    )
    return scene


def test_out_run_emits_a_pcb_manifest(tmp_path: Path) -> None:
    """gr513754 — a pcb Board is a whole run's product: ``o.board(b)``
    has ``finish()`` write the ``kind='pcb'`` manifest (board +
    requests); a Board handed to ``block`` routes to ``o.board``, and
    the se rows refuse to mix with a declared board either way."""
    import precis_geom.pcb as pcb

    b = pcb.Board("t")
    gnd = b.net("GND")
    j1 = b.part("J1", lcsc="C1")
    j1["1"].etype("power_in", max_current_a=0.1, max_voltage_v=5.0, assume="header gnd")
    gnd.tie(j1["1"])
    out_dir = tmp_path / "out" / "b1"
    with out.run(out_dir, work_root=tmp_path) as o:
        o.block("board", b)  # a Board routes to o.board
        with pytest.raises(ValueError, match="kind='pcb'"):
            o.block("p", _strip_scene())
        with pytest.raises(ValueError, match="kind='pcb'"):
            o.instance("i", template="p")
        with pytest.raises(ValueError, match="kind='pcb'"):
            o.connect("p.tail", "i.top")
        with pytest.raises(ValueError, match="kind='pcb'"):
            o.ray("r1", block="p", length="1 mm")
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "pcb"
    assert manifest["board"]["components"][0]["refdes"] == "J1"
    assert manifest["requests"] == []
    assert not (out_dir / "blocks").exists()  # routed, no block file
    doc = trace_schema.loads((out_dir / "trace.json").read_text(encoding="utf-8"))
    assert any(f["qual"] == "out.board" for f in doc["frames"])

    out_dir_req = tmp_path / "out" / "b1r"
    with out.run(out_dir_req, work_root=tmp_path) as o:
        o.board(b, requests=[{"op": "place", "key": "k"}])
    manifest = json.loads((out_dir_req / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"] == [{"op": "place", "key": "k"}]

    out_dir2 = tmp_path / "out" / "b2"
    with out.run(out_dir2, work_root=tmp_path) as o:
        o.block("p", _strip_scene())
        with pytest.raises(ValueError, match="cannot mix"):
            o.board(b)
