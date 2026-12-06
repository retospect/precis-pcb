"""Record one database dispatch, including its inputs and its host-owned outputs."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from precis.dispatch import Hub
from precis.jobs.checklist_sync import sync_all
from precis.workers.executors import _common
from precis.workers.executors._context import DispatchContext
from precis.workers.job_types import get_job_type
from precis_pcb import review
from precis_pcb.checklist_bridge import MECH_ENV_CHECKLIST
from precis_pcb.checklists import checklists_dir
from precis_pcb.export_files import _plain
from precis_pcb.handler import PcbHandler
from tests._pcb_outline import closed_outline
from tests.port_ops import Call, _op, _part_numbers, _snapshot, op_answer
from tests.port_puts import _catalog, _jobs
from tests.port_reads import DESIGNS
from tests.test_pcb_argue_job import _fake_route, _seed
from tests.test_pcb_measure_builder_shape import _board as measure_board
from tests.test_pcb_review_job import _PASS, _Model
from tests.test_pcb_review_job import _board as review_board
from tests.test_pcb_topo import _all_fixed_design
from tests.test_pcb_topo_job_inputs import _FLEX
from tests.workers.test_pcb_place import _CROSSED_INBOARD, _RIPUP, _seed_ripup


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


def _job(store, case, slug):
    ref = store.get_ref(kind="pcb", id=slug, include_deleted=True)
    assert ref is not None, (case.name, slug)
    # _jobs orders the board's jobs by ref_id. Two reviews can have identical
    # parameters and different idempotency keys after the intervening edit.
    row = next(
        r for r in reversed(_jobs(store, ref.id)) if r["job_type"] == case.job_type
    )
    job = store.get_ref(kind="job", id=row["ref_id"])
    assert job is not None
    assert job.meta["params"] == {"pcb_ref_id": ref.id, **case.params}, case.name
    return job


def job_context(store, job, case, *, host=None, persist=False):
    """Record the callbacks in order. With a real job, also perform each callback."""
    events = []
    requests = []
    renewals = 0

    def append_chunk(kind, text):
        events.append({"call": "append_chunk", "kind": kind, "text": text})
        if persist:
            _common.append_chunk(store, job.id, kind, text)

    def record_failure(message, **kwargs):
        events.append({"call": "record_failure", "message": message, "kwargs": kwargs})
        if persist:
            _common.record_failure(
                store, job.id, message, gripe_rollback=None, **kwargs
            )

    def set_meta(**fields):
        events.append({"call": "set_meta", "kwargs": deepcopy(fields)})
        if persist:
            with store.tx() as conn:
                _common.set_meta(conn, job.id, **fields)

    def set_status(value):
        events.append({"call": "set_status", "value": value})
        if persist:
            _common.set_status(store, job.id, value)

    def renew():
        nonlocal renewals
        renewals += 1
        events.append({"call": "renew_lease"})
        return True

    fields = dict(
        store=store,
        ref_id=job.id,
        title=job.title,
        meta=job.meta,
        set_status=set_status,
        append_chunk=append_chunk,
        set_meta=set_meta,
        record_failure=record_failure,
        is_cancel_requested=lambda: False,
        renew_lease=renew,
    )
    fake = (
        _Model(case.model) if case.job_type == "pcb_review" else _fake_route(case.model)
    )

    def route(req):
        events.append({"call": "model_request", "index": len(requests)})
        requests.append(
            {
                k: getattr(req, k)
                for k in ("tier", "source", "prompt", "max_usd", "timeout_s", "ref_id")
            }
        )
        assert case.model is not None, f"{case.name}: unexpected model call"
        return fake(req)

    if host is None:
        ctx = DispatchContext(**fields)
    else:
        ctx = SimpleNamespace(host=host, **fields)
        ask = host.models.ask

        def ask_host(**request):
            events.append({"call": "model_request", "index": len(requests)})
            requests.append(deepcopy(request))
            assert case.model is not None, f"{case.name}: unexpected model call"
            host.models.answers.append(fake(SimpleNamespace(**request)))
            return ask(**request)

        host.models.ask = ask_host

    return (
        ctx,
        route,
        lambda: dict(events=events, requests=requests, lease_renewals=renewals),
    )


def run_job(store, case: JobCase, slug: str) -> dict:
    """Dispatch the prepared job synchronously and record the callback order."""
    job = _job(store, case, slug)
    ctx, route, result = job_context(store, job, case, persist=True)
    spec = get_job_type(case.job_type)
    assert spec is not None and spec.dispatch is not None
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("precis.utils.llm.router.route", route)
        spec.dispatch(ctx, spec)
    recorded = result()
    events = recorded["events"]
    assert bool(recorded["requests"]) == (case.model is not None), case.name
    assert any(e["call"] == "record_failure" for e in events) == case.fails, (
        case.name,
        events,
    )
    return recorded


def _outside(store, case, job):
    # Read back the job BY ITS OWN NUMBER. The run files live inside the
    # stored job.meta.topo_run, beside run_record. A design export includes
    # neither that ref, its STATUS tag nor its chunks.
    ref = store.get_ref(kind="job", id=job.id)
    result = {
        "job": asdict(ref),
        "tags": sorted(str(t) for t in store.tags_for(job.id)),
        "chunks": [asdict(c) for c in store.chunks.list_chunks_for_ref(job.id)],
        "events": [
            asdict(e) for e in reversed(store.events_for(job.id, limit=1_000_000))
        ],
    }
    number = job.meta["params"]["pcb_ref_id"]
    if case.job_type == "pcb_place":
        result["snapshot"] = store.pcb_netlist_snapshot_latest(number)
    elif case.job_type == "pcb_argue":
        result["notes"] = store.pcb_notes_list(number)
    else:
        result["verdicts"] = {
            name: store.checklist_verdicts_latest_for_target(
                target_ref_id=number, checklist_id=cl["id"]
            )
            for name in (review.CHECKLIST, MECH_ENV_CHECKLIST)
            if (cl := store.checklist_get(name)) is not None
        }
    return result


def _prepare(handler, case, slug):
    store = handler.store
    if case.previous is None:
        if case.design is not None:
            DESIGNS[case.design](handler, slug=slug)
        elif case.job_type == "pcb_argue":
            ref = _seed(handler, store, slug, outline=True)
            for name, body, about in case.questions:
                store.pcb_note_insert(
                    ref.id, name=name, kind="question", body=body, about=about
                )
            # PcbHandler has no argue op. This is the JobHandler.put used by
            # test_pcb_parent_kind_accepts_the_job.
            handler.hub.sibling("job").put(
                job_type=case.job_type,
                executor="job_inproc",
                parent_id=ref.id,
                params={"pcb_ref_id": ref.id, **case.params},
            )
        elif case.job_type == "pcb_review":
            review_board(store, slug)
        elif case.name == "002-place-rip-fixed":
            _seed_ripup(store, slug, deepcopy(_RIPUP))
    for call in case.setup:
        answer = op_answer(handler, slug, call)
        assert not answer.startswith("REFUSED "), (case.name, call, answer)
        if call[1].get("args", {}).get("op") in ("place", "review"):
            assert " — enqueued" in answer, (case.name, answer)

    if case.name == "018-review-settled":
        # A reviewer settled this item between enqueue and dispatch. A put
        # after settlement would correctly decline to queue a job at all.
        ref = store.get_ref(kind="pcb", id=slug)
        (item,) = review.queue(store, ref.id, item=_ITEM).todo
        store.checklist_verdict_insert(
            target_ref_id=ref.id,
            checklist_id=item.item["checklist_id"],
            item_name=_ITEM,
            item_rev=item.item["rev"],
            verdict="pass",
            evidence={"reason": "checked before dispatch"},
        )


def _json(path, value):
    path.write_text(
        json.dumps(_plain(value), sort_keys=True, indent=1, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _board_id(store, ref_id):
    """The number of the design's board row. The topo manifest hashes it
    with the graph, and documents have no such number."""
    board = store.pcb_load(ref_id).get("board")
    return None if board is None else int(board["board_id"])


def job_before(handler, case, slug, root):
    # Each outer case owns a design. Save both dispatches of a sequence on
    # that identity, including the first verdict / flex-slot snapshot.
    previous_id = None
    if case.previous is not None:
        previous_id = _record(handler, case.previous, slug, root / "previous")
    _prepare(handler, case, slug)
    store = handler.store
    job = _job(store, case, slug)
    assert job.id != previous_id, (case.name, "expected a new job on the edited design")
    ref_id = job.meta["params"]["pcb_ref_id"]
    ids = {ref_id: slug}
    _snapshot(store, root / "before", [slug], ids)
    meta = {
        "slug": slug,
        "ref_id": ref_id,
        "board_id": _board_id(store, ref_id),
        "params": job.meta["params"],
        "catalog": _catalog(store, parts=_part_numbers(store, ids, case.setup)),
        "outside_before": _outside(store, case, job),
    }
    return job, meta


def _record(handler, case, slug, root):
    job, meta = job_before(handler, case, slug, root)
    store = handler.store
    _json(root / "job.json", run_job(store, case, slug))
    _snapshot(store, root / "after", [slug], {meta["ref_id"]: slug})
    meta["outside"] = _outside(store, case, job)
    _json(root / "meta.json", meta)
    return job.id


def dump_jobs(store, out: Path) -> None:
    assert sync_all(store, src_dir=checklists_dir())["status"] == "ok"
    for case in JOBS:
        _record(
            PcbHandler(hub=Hub(store=store)), case, f"job-{case.name}", out / case.name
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
