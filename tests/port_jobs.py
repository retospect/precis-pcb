"""Cases and expected differences for the recorded job dispatches."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from tests._pcb_outline import closed_outline
from tests.port_data import plain
from tests.port_ops import Call, _op
from tests.test_pcb_measure_builder_shape import _board as measure_board
from tests.test_pcb_review_job import _PASS
from tests.test_pcb_topo import _all_fixed_design
from tests.test_pcb_topo_job_inputs import _FLEX
from tests.workers.test_pcb_place import _CROSSED_INBOARD


@dataclass(frozen=True)
class JobCase:
    name: str
    job_type: str
    design: str | None
    setup: tuple[Call, ...]
    # The design number is allocated at setup. For a handler enqueue these
    # are expectations only: dispatch gets the actual job row's meta.params.
    params: dict[str, Any]
    model: str | dict[str, Any] | None = None
    fails: bool = False
    previous: JobCase | None = None
    questions: tuple[tuple[str, str, list[str]], ...] = ()


def _place(name, *setup, design=None, previous=None, fails=False, delete=False, **opts):
    params = {"iters": 100, "seed": 1, **opts}
    calls = (*setup, _op("place", **params))
    if delete:
        calls += (("delete", {}),)
    return JobCase(
        name, "pcb_place", design, calls, params, fails=fails, previous=previous
    )


def _batch(args) -> Call:
    return "put", {"args": args}


# The default anneal, a bounded iteration count and explicit seed, preferred
# snap, hard align, support groups and force; authored copper rip-up; topo
# placement alone, flex-slot snapshot/re-solve, compact and flow objectives,
# and the opt-in second (route) stage. An empty graph and conflicting pin
# declarations fail in dispatch; deleting a queued board empties its graph.
_ALIGN = {
    "metric": "align",
    "operands": [{"instance": "C1"}, {"instance": "U1"}],
    "meta": {"axis": "x"},
    "goal": 0.05,
    "strength": "hard",
}
_GROUPED = measure_board((15.13, 14.37), _ALIGN)
_GROUPED["nets"] = [{**n, "current": 0.001} for n in _GROUPED["nets"]]
# A series pair with two distinct outer nets, as in test_pcb_support_groups.
# Leave the pair unplaced so the first placement has no DRC baseline.
_GROUPED["components"].extend(
    {"refdes": name, "footprint": "P2", "pins": [{"name": "1"}, {"name": "2"}]}
    for name in ("D1", "R1")
)
_GROUPED["nets"].extend(
    {"name": n, "current": 0.001} for n in ("LINK", "PLUS", "MINUS")
)
_GROUPED["connections"].extend(
    [
        {"net": "LINK", "refdes": "D1", "pin": "1"},
        {"net": "MINUS", "refdes": "D1", "pin": "2"},
        {"net": "LINK", "refdes": "R1", "pin": "1"},
        {"net": "PLUS", "refdes": "R1", "pin": "2"},
    ]
)

# Both pads start inside the arms of a U. Recentring the pack pulls them
# into its cutout: the same seed gives a real refusal and a forced commit.
_CUTOUT = measure_board((17.5, 10.0))
_CUTOUT["components"][0]["x"] = 2.5
_CUTOUT["nets"] = [{**n, "current": 0.001} for n in _CUTOUT["nets"]]
_CUTOUT["features"][0]["geom"]["path"] = [
    [0, 0],
    [20, 0],
    [20, 20],
    [15, 20],
    [15, 5],
    [5, 5],
    [5, 20],
    [0, 20],
]
# The mesh cannot triangulate the fixed pad outside this board. Placement
# commits, then routing emits its summary and records non-convergence.
_OFF_BOARD = _all_fixed_design()
_OFF_BOARD["features"] = [closed_outline(0, 0, 60, 60)]
_OFF_BOARD["components"][0]["x"] = 70
# The singleton-plane case in test_pcb_topo_job_inputs: a real route pass
# with no copper to replace. The job reports the stored counts separately.
_SINGLETON = {
    "components": [_CROSSED_INBOARD["components"][0]],
    "nets": [{"name": "GND", "class": "gnd", "current": 0.001}],
    "connections": [{"net": "GND", "refdes": "A", "pin": "1"}],
    "features": _CROSSED_INBOARD["features"],
    "planes": [{"net": "GND", "layer": "In1.Cu"}],
}
_CONFLICT = deepcopy(_FLEX)
_CONFLICT["components"][0]["pin_decls"]["slots"] = [
    {"name": name, "net": "SDA", "pins": ["P1", "P2"]} for name in ("A1", "A2", "A3")
]
_SLOTS = _place("003-place-slots", _batch(_FLEX), placer="topo", iters=200)

# test_pcb_argue_job's shorted-pad, named-question, typed-handle, empty
# queue and failed-model scenarios. Its successful fake speaks free prose.
# The proposed edit and bounded verification exercise the other two kinds
# of answer specified in argue.act_prompt.
_SHORT = ("q-shorted", "R1.2 and R2 look shorted — are they?", ["R1.2", "R2"])
_CHANGE = ("q-move", "Move R1 closer to R2?", ["R1", "R2"])
_VERIFY = ("q-verify", "Can outline:0 and net:SIG withstand vibration?", [])


def _argue(name, model, *questions, fails=False, **params):
    return JobCase(
        name, "pcb_argue", None, (), params, model, fails, questions=questions
    )


# From test_pcb_review_job: _PASS (unknown anchors are dropped), the fail
# with a correction, the current not-checkable verdict, and invalid prose.
_ITEM = "current-budget-per-rail"
_FAIL_VERDICT = {
    "verdict": "fail",
    "reason": "no decoupling cap near U1",
    "quote": "VCC: U1.1 R1.1",
    "correction": "place a 100nF cap on VCC within 5mm of U1/1",
    "anchors": ["U1"],
    "inputs": [],
}
_NO_FACTS = {
    "verdict": "not_checkable",
    "reason": "no datasheet facts for C1",
    "anchors": ["R1"],
    "inputs": ["margin:fixed-derating"],
}


def _review(name, model, *edits, previous=None, fails=False, delete=False):
    # page_size belongs to the handler. Read its translation to limit back
    # from the queued job, just as for every place case.
    setup = (*edits, _op("review", item=_ITEM, page_size=1))
    if delete:
        setup += (("delete", {}),)
    return JobCase(
        name,
        "pcb_review",
        None,
        setup,
        {"item": _ITEM, "limit": 1},
        model,
        fails,
        previous,
    )


_PASS_CASE = _review("014-review-pass", _PASS)

JOBS = [
    _place(
        "001-place-groups-snap-align",
        _batch(_GROUPED),
        groups=True,
        snap=True,
    ),
    _place("002-place-rip-fixed", force=True),
    _SLOTS,
    _place(
        "004-place-route-after-slots",
        previous=_SLOTS,
        placer="topo",
        route=True,
        iters=200,
        seed=2,
        preset="flow",
    ),
    _place("005-place-empty", _batch({}), fails=True),
    _place("006-place-gone", design="crossed", delete=True, fails=True),
    _place(
        "007-place-route-two-nets",
        _batch(_CROSSED_INBOARD),
        placer="topo",
        route=True,
        iters=200,
    ),
    _place("008-place-pin-conflict", _batch(_CONFLICT), placer="topo", fails=True),
    _argue(
        "009-argue-geometry", "R1.2's land is 9.3mm from R2's; not shorted.", _SHORT
    ),
    _argue(
        "010-argue-change",
        "Move R1 toward R2 and check clearance on net:SIG.",
        _SHORT,
        _CHANGE,
        question="q-move",
    ),
    _argue(
        "011-argue-verification",
        "Vibration has not been checked by the placement DRC.",
        _VERIFY,
        _SHORT,
        limit=1,
    ),
    _argue("012-argue-empty-answer", "", _SHORT, fails=True),
    _argue("013-argue-no-questions", None),
    _PASS_CASE,
    _review("015-review-fail-verdict", _FAIL_VERDICT),
    _review("016-review-not-checkable", _NO_FACTS),
    _review("017-review-invalid", "I think it is fine", fails=True),
    _review("018-review-settled", None),
    _review("019-review-gone", None, delete=True, fails=True),
    _review(
        "020-review-after-move",
        _NO_FACTS,
        _op("move", refdes="R1", x=8.0, y=4.0),
        previous=_PASS_CASE,
    ),
    _argue("021-argue-missing-question", None, _SHORT, question="gone", fails=True),
    _place("022-place-refuse-worse", _batch(_CUTOUT), iters=50, fails=True),
    _place("023-place-force-worse", _batch(_CUTOUT), iters=50, force=True),
    _place(
        "024-place-route-off-board",
        _batch(_OFF_BOARD),
        iters=50,
        placer="topo",
        route=True,
        fails=True,
    ),
    _place(
        "025-place-route-singleton",
        _batch(_SINGLETON),
        iters=50,
        placer="topo",
        route=True,
    ),
]

LEFT_OUT = {
    "route op": "PcbHandler refuses the retired op. The routing dispatch is place with placer=topo and route=True.",
    "replay": "PcbHandler._replay_op serves a prior run without dispatching a job.",
    "dry_run": "pcb_place has no dry_run parameter or dispatch branch.",
    "field_polish": "The handler accepts this retired option; the dispatch does not read it.",
}


def _json(path, value):
    path.write_text(
        json.dumps(plain(value), sort_keys=True, indent=1, allow_nan=False) + "\n",
        encoding="utf-8",
    )


JOB_LIVE_ONLY = {
    c.name: "The host owns the checklist, its assignment, items and verdicts."
    for c in JOBS
    if c.job_type == "pcb_review" and ("delete", {}) not in c.setup
}
JOB_OPEN = {
    "004-place-route-after-slots": (
        "Equal in the live comparison, where both paths run on one platform. "
        "Against a recording made on another platform nine masks.json "
        "via_prevent vertices differ in the last digit after the polygon "
        "buffer, union and opening."
    ),
}

JOB_DIFFERS = {
    **{
        c.name: {"new_run"}
        for c in JOBS
        if c.job_type == "pcb_review" and c.model is not None
    },
    **{
        c.name: {"note_time"}
        for c in JOBS
        if c.job_type == "pcb_argue" and c.model and not c.fails
    },
    **{c.name: {"snapshot_time"} for c in JOBS if c == _SLOTS or c.previous == _SLOTS},
}
# The topo manifest hashes pcb_graph as the job read it, the number of the
# board row with it. Documents have no board row: the reader gives the
# design's number there. `board_hash` and the `run_hash` over it are
# therefore never the database's. The comparison computes both for either
# number (`meta.json` records the board row's) and holds the rest equal.
for _name in (
    "003-place-slots",
    "004-place-route-after-slots",
    "007-place-route-two-nets",
    "024-place-route-off-board",
    "025-place-route-singleton",
):
    JOB_DIFFERS.setdefault(_name, set()).add("board_number")
