"""Render ANY pcb design fixture to an SVG a human can peek at.

An env-gated utility lane, not an assertion suite — the acceptance
fixtures (``test_pcb_reference_end_to_end.py``,
``test_pcb_fab_render_all_layers.py``, ``test_pcb_second_reference_
end_to_end.py``) own the baselines; this exists so "author a board, look
at it" doesn't require writing a new test per design. Skipped entirely
unless ``PRECIS_PCB_RENDER_FIXTURE`` is set, so it costs the gate one
skip line.

    PRECIS_PCB_RENDER_FIXTURE=nano_oc_switch.json \\
    PRECIS_PCB_RENDER_OUT=board_nano.svg \\
    PRECIS_PCB_RENDER_SEED=2 \\
    UV_WITH="--with shapely" scripts/test tests/test_pcb_render_fixture.py -q -s

- ``PRECIS_PCB_RENDER_FIXTURE``: fixture filename under
  ``tests/fixtures/pcb/`` (or an absolute path).
- ``PRECIS_PCB_RENDER_OUT``: where the fab-level SVG is written
  (default ``board_fixture.svg`` in the repo root, gitignored via
  ``board*.svg``).
- ``PRECIS_PCB_RENDER_SEED``: the anneal draw (default 1). Seeds differ —
  see the multi-seed fixtures' own docstrings — so re-render a few if
  the first draw looks congested.

The fixture JSON may carry an optional top-level ``"planes"`` key — a
list of ``{"layer": ..., "net": ...}`` entries — declaring copper pours
the same way ``test_pcb_fab_render_all_layers.py`` does inline. Planes
are DECLARED, not discovered (see that file's docstring), so a fixture
authored without one renders with no fill at all. This key is popped
before the design is created (it isn't part of the create-op schema) and
each entry is applied via ``op='plane_net'`` before place. (Routing is
retired — the render shows the placed board: pads + authored copper,
no tracks.)

The DRC tally is PRINTED (run with ``-s``), never asserted: a peek
utility that fails on an imperfect board can't show you the imperfection.
"""

from __future__ import annotations

import collections
import json
import os
from pathlib import Path
from typing import Any

import pytest

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not os.environ.get("PRECIS_PCB_RENDER_FIXTURE"),
        reason="render utility: set PRECIS_PCB_RENDER_FIXTURE to use",
    ),
]

_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "pcb"


def test_render_the_named_fixture_to_svg(
    handler, records, run_queued_place, design, job_reader
) -> None:
    name = os.environ["PRECIS_PCB_RENDER_FIXTURE"]
    path = Path(name) if os.path.isabs(name) else _FIXTURE_DIR / name
    with path.open(encoding="utf-8") as fh:
        batch: dict[str, Any] = json.load(fh)
    planes = batch.pop("planes", None) or []
    seed = int(os.environ.get("PRECIS_PCB_RENDER_SEED", "1"))
    out = Path(os.environ.get("PRECIS_PCB_RENDER_OUT", "board_fixture.svg"))

    assert "created" in handler.put(id="renderfixture", args=batch).body
    for entry in planes:
        resp = handler.put(
            id="renderfixture",
            args={"op": "plane_net", "layer": entry["layer"], "net": entry["net"]},
        )
        assert "assigned to plane layer" in resp.body
    place_args: dict[str, Any] = {"op": "place", "seed": seed}
    # Optional anneal budget override — the job default converges the small
    # boards but can leave a long coordinated walk (a hard proximity
    # measure dragging a part across the board) unfinished.
    if os.environ.get("PRECIS_PCB_RENDER_ITERS"):
        place_args["iters"] = int(os.environ["PRECIS_PCB_RENDER_ITERS"])
    assert "enqueued" in handler.put(id="renderfixture", args=place_args).body
    ref = records.get_ref(kind="pcb", id="renderfixture")
    assert ref is not None
    run_queued_place(ref.id)

    svg = handler.get(id="renderfixture", view="svg", args={"level": "fab"}).body
    out.write_text(svg, encoding="utf-8")

    # DRC is pull-based (see test_pcb_fab_render_all_layers.py's warning):
    # run it so the tally below is a measurement, not a vacuous empty list.
    from precis_pcb import check_run

    reader = job_reader(ref.id)
    check_run.run(reader, ref.id, reader.pcb_load(ref.id), record=True)
    checks = design("renderfixture").checks
    findings = checks[-1]["findings"] if checks else []
    tally = collections.Counter(
        str(f["rule"]) for f in findings if f["severity"] == "error"
    )
    print(f"\nrendered {path.name} seed={seed} -> {out} ({len(svg)} bytes)")
    print(f"DRC error tally (informational): {dict(tally) or 'CLEAN'}")
    # Copper-missing findings name their net — print them so "which nets
    # failed?" doesn't need a second probe run. (The persisted finding rows
    # carry rule/severity/detail/objects — no `where` column; the net name
    # lives in the detail sentence.)
    for f in findings:
        if f["severity"] == "error" and f["rule"] in ("unrouted", "connectivity"):
            print(f"  {f['rule']}: {f['detail']}")
