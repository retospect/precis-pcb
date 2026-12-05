"""structure-workspaces slice 2 — construction-trace acceptance.

- two runs of an unchanged script give identical trace keys;
- three same-site calls in one loop are ``#0..#2``;
- a 2k same-site-call fixture collapses past 64;
- ``precis_ws.out`` writes ``manifest.json`` + ``trace.json``;
- trace CPU overhead stays below the per-call characterization budget;
  the spec's 5 % build-time target is not a relative assertion here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from precis_geom import trace
from precis_ws import out

pytestmark = pytest.mark.filterwarnings("ignore")

# The test module poses as ``/work`` user code for the user-frame walk.
_WORK_ROOT = Path(__file__).resolve().parent.parent


def test_out_board_writes_pcb_manifest(tmp_path: Path, monkeypatch) -> None:
    """gr513754 — the sandbox lane's ``out.board(b)`` writes the
    ``kind='pcb'`` manifest at ``finish``; a Board handed to
    ``out.block`` routes to ``out.board``, and se rows refuse once a
    board is declared."""
    import precis_geom.pcb as pcb

    monkeypatch.setenv("PRECIS_WS_OUT_DIR", str(tmp_path / "out"))
    out._reset()
    b = pcb.Board("t")
    gnd = b.net("GND")
    j1 = b.part("J1")
    j1["1"].etype("power_in", max_current_a=0.1, max_voltage_v=5.0, assume="header gnd")
    gnd.tie(j1["1"])
    with trace.run(work_root=_WORK_ROOT):
        out.block("board", b)  # a Board routes to out.board
        with pytest.raises(ValueError, match="kind='pcb'"):
            out.block("p", "box:w1")
        od = out.finish()
    manifest = json.loads((od / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "pcb"
    assert manifest["board"]["components"][0]["refdes"] == "J1"
    assert manifest["board"]["nets"][0]["name"] == "GND"
    out._reset()
