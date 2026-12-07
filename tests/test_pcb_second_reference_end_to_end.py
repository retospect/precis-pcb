"""Motor/power-board second reference vehicle — place measured for real,
seeds 1-5, mirroring ``tests/test_pcb_reference_end_to_end.py``'s
structure.

``put(op='route')`` is retired (gr515107, Reto 2026-10-25: the vector
router was deleted, tag ``vroute-final``; topo route rides
``op='place'`` with ``placer='topo'``, ``route=True`` — this file drains
place-only jobs, so no route runs). The ``put(op='route')`` leg this
file used to drive — and the paired DRC/routed-count measurement it
existed to report (docs/backlog/pcb-engine-plan.md's §"Obligations to
the paper" item 3) — died with it. Every fanout>=2 net now reads
``unrouted`` and that is the expected state, not a failure; and on this
no-copper board ``view='drc'`` answers a pads-only pass whose only
errors are the per-net ``unrouted`` rows — the expected unrouted
signature, asserted as such below.

What remains: the place job must still drain cleanly across seeds 1-5 —
per-seed parametrization rather than one 5-seed loop for the same reason
the nano sweep does it (a single test pinned whole to one shard can't be
balanced away, gr495187). The structural pins live in the sibling,
``test_pcb_second_reference_design.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

FIXTURE = Path(__file__).parent / "fixtures" / "pcb" / "motor_power_reference.json"

_SEEDS = (1, 2, 3, 4, 5)


def _fanout(connections: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for conn in connections:
        counts[conn["net"]] = counts.get(conn["net"], 0) + 1
    return counts


@pytest.mark.timeout(300)  # CI worst ~120s x2.5 for runner variance (gr503084)
@pytest.mark.parametrize("seed", _SEEDS)
@pytest.mark.nightly(
    reason="42 s at run 42354225792 (me580555, gate-s2): tests >=30 s run on the nightly FULL shape (the gate's soak also deselects -m 'not nightly'), off the 5-minute gate"
)
def test_motor_power_board_place_seed(
    handler, records, run_place_work, seed: int
) -> None:
    """One test per seed, not one 5-seed loop — the same discipline the
    nano sweep uses (per-seed ids spread over the shards; a single test
    pinned whole to one shard can't be balanced away, gr495187)."""
    with FIXTURE.open(encoding="utf-8") as fh:
        design: dict[str, Any] = json.load(fh)

    fanout = _fanout(design["connections"])
    fanout2_nets = {name for name, n in fanout.items() if n >= 2}

    slug = f"motor-power-ref-s{seed}"
    created = handler.put(id=slug, args=design)
    assert "created" in created.body
    ref = records.get_ref(kind="pcb", id=slug)
    assert ref is not None

    t0 = time.perf_counter()
    place_resp = handler.put(id=slug, args={"op": "place", "seed": seed})
    assert "pcb_place" in place_resp.body
    run_place_work(place_resp)
    runtime_s = time.perf_counter() - t0

    # Routing is retired (gr515107): every fanout>=2 net stays 'unrouted'
    # — the expected state, not a failure. Was the routed-count
    # measurement; the honest population stays fanout >= 2, computed off
    # the fixture so a fixture edit can't drift the two apart.
    target, ref = handler._read_target(ref.slug)
    status_rows = target.store.pcb_route_status(ref.id)
    non_unrouted = [
        (row["name"], row["status"])
        for row in status_rows
        if row["name"] in fanout2_nets and row["status"] != "unrouted"
    ]
    assert not non_unrouted, (
        f"expected every fanout>=2 net 'unrouted' (no route ran), got {non_unrouted}"
    )

    # view='drc' on this no-copper board runs a pads-only pass whose
    # only errors are the per-net `unrouted` rows — the expected
    # unrouted signature (a board with real cached pads gets a real
    # findings table, not the no-copper bail).
    drc = handler.get(id=slug, view="drc")
    assert "(pads-only DRC — no routed copper yet)" in drc.body
    error_rules = {
        cols[2]
        for line in drc.body.splitlines()
        if len(cols := line.split("\t")) > 2 and cols[1] == "error"
    }
    # gr537719 fixed: the placer's label_room term reserves refdes label
    # room off the outline — no silk_missing on any seed.
    assert error_rules == {"unrouted"}, f"unexpected error rules: {error_rules}"

    # ---- report: printed for the human, not hidden behind -q ----------
    print(
        f"\n\n# motor_power_reference — seed {seed}\n"
        f"seed={seed}  unrouted_fanout2={len(fanout2_nets)}  "
        f"runtime={round(runtime_s, 2)}s"
    )
