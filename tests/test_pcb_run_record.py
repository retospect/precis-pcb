"""design-rerun-pull S1 (gr512900): terminal ``pcb_place`` jobs carry a
``meta.run_record``; ``_enqueue_op`` looks the resubmit's digest up
against terminal records and serves the stored result verbatim — no
anneal minted — or replays a refused run's verdict as a refusal.

Drives the REAL path end to end: ``put(args={'op':'place'})`` mints the
job, the memory host dispatches it, and a second ``put`` either
replays or enqueues — the fake-ctx tests in ``tests/workers/
test_pcb_place.py`` cover the anneal internals.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from precis.errors import BadInput
from precis.store import Tag
from precis_pcb import run_record
from precis_pcb.job_types import pcb_place
from tests._pcb_outline import closed_outline
from tests.host_fixtures import edit_design

_CROSSED: dict[str, Any] = {
    "components": [
        {"refdes": "A", "label": "ic", "x": 0.0, "y": 0.0, "pins": [{"name": "1"}]},
        {"refdes": "B", "label": "ic", "x": 2.0, "y": 2.0, "pins": [{"name": "1"}]},
        {"refdes": "C", "label": "ic", "x": 0.0, "y": 2.0, "pins": [{"name": "1"}]},
        {"refdes": "D", "label": "ic", "x": 2.0, "y": 0.0, "pins": [{"name": "1"}]},
    ],
    "nets": [
        {"name": "N1", "class": "signal", "current": 0.001},
        {"name": "N2", "class": "signal", "current": 0.001},
    ],
    "connections": [
        {"net": "N1", "refdes": "A", "pin": "1"},
        {"net": "N1", "refdes": "B", "pin": "1"},
        {"net": "N2", "refdes": "C", "pin": "1"},
        {"net": "N2", "refdes": "D", "pin": "1"},
    ],
    "features": [closed_outline()],
}


def _poses(board):
    return {
        i["refdes"]: (i["x"], i["y"], i.get("rot", 0))
        for i in board.batch()["components"]
    }


def _job_meta(records, ref_id):
    (job,) = records.recent_refs(["job"], parent_id=ref_id, limit=None)
    return {"ref_id": job.id, **job.meta}


def _place(handler, slug: str, **extra: Any) -> str:
    resp = handler.put(id=slug, args={"op": "place", "iters": 2000, "seed": 1, **extra})
    return resp.body


def _run_once(handler, records, run_job, slug, ref_id, **params):
    assert "enqueued" in _place(handler, slug, **params)
    (job,) = records.recent_refs(["job"], parent_id=ref_id, limit=None)
    assert Tag.closed("STATUS", "queued") in records.tags_for(job.id)
    run_job("pcb_place", job.id)


def test_committed_run_records_pose_map_and_digests(
    records,
    seed_board,
    run_job,
    handler,
    design,
) -> None:
    ref_id = seed_board("rr-rec", _CROSSED)
    _run_once(handler, records, run_job, "rr-rec", ref_id)
    meta = _job_meta(records, ref_id)
    rec = meta.get("run_record")
    assert rec is not None
    assert rec["schema"] == run_record.RUN_RECORD_SCHEMA
    assert rec["code_version"] == run_record.RUN_RECORD_CODE_VERSION
    assert rec["outcome"] == "committed"
    assert rec["op"] == "place" and rec["placer"] == "anneal"
    assert rec["input_digest"] and rec["result_digest"]
    assert rec["input_digest"] != rec["result_digest"]
    written = _poses(design("rr-rec"))
    assert {r: (p["x"], p["y"], p["rot"]) for r, p in rec["poses"].items()} == written
    assert all(p["side"] in ("top", "bottom") for p in rec["poses"].values())


def test_unchanged_resubmit_replays_no_new_job(
    records,
    seed_board,
    run_job,
    handler,
    design,
) -> None:
    ref_id = seed_board("rr-hit", _CROSSED)
    _run_once(handler, records, run_job, "rr-hit", ref_id)
    job_id = _job_meta(records, ref_id)["ref_id"]
    placed = _poses(design("rr-hit"))
    body = _place(handler, "rr-hit")
    assert f"replayed run {job_id}" in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 1, (
        "a resubmit must mint no second anneal"
    )
    assert _poses(design("rr-hit")) == placed, "replay must be bit-identical"


def test_rewound_board_hits_input_digest_and_reapplies(
    records,
    seed_board,
    run_job,
    handler,
    design,
    host,
) -> None:
    """The stored-and-recovered case: poses rolled back to the pre-run
    state resubmit as a NEW digest — the input side of the record — and
    the stored result is written back verbatim."""
    ref_id = seed_board("rr-rewind", _CROSSED)
    before = _poses(design("rr-rewind"))
    _run_once(handler, records, run_job, "rr-rewind", ref_id)
    placed = _poses(design("rr-rewind"))
    assert placed != before
    with edit_design(host, "rr-rewind") as saved:
        for refdes, (x, y, rot) in before.items():
            saved.poses[refdes].update(x=x, y=y, rot=rot)
    body = _place(handler, "rr-rewind")
    assert "replayed run" in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 1
    assert _poses(design("rr-rewind")) == placed


def test_unreadable_record_is_a_miss_not_a_failure(
    records,
    seed_board,
    run_job,
    handler,
) -> None:
    ref_id = seed_board("rr-corrupt", _CROSSED)
    _run_once(handler, records, run_job, "rr-corrupt", ref_id)
    job_id = _job_meta(records, ref_id)["ref_id"]
    records.update_ref(
        job_id,
        meta_patch={"run_record": {"schema": "precis_pcb-run/999", "code_version": 99}},
    )
    body = _place(handler, "rr-corrupt")
    assert "replayed run" not in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 2, (
        "an unreadable record must cost the hit, not the run"
    )


def test_placer_code_version_mismatch_is_a_miss(
    records,
    seed_board,
    run_job,
    handler,
) -> None:
    """The placer's OWN code version rides the record (the anneal's
    ``ANNEAL_CODE_VERSION``, topo's ``CODE_VERSION``) — a stored run made
    by different placer code is skipped, never replayed."""
    ref_id = seed_board("rr-placer-ver", _CROSSED)
    _run_once(handler, records, run_job, "rr-placer-ver", ref_id)
    meta = _job_meta(records, ref_id)
    rec = meta["run_record"]
    assert rec["placer_code_version"] == run_record.placer_code_version("anneal")
    job_id = meta["ref_id"]
    records.update_ref(
        job_id, meta_patch={"run_record": {**rec, "placer_code_version": 0}}
    )
    body = _place(handler, "rr-placer-ver")
    assert "replayed run" not in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 2, (
        "a placer-version mismatch must cost the hit, not the run"
    )


def test_footprint_swap_is_a_miss(
    records,
    seed_board,
    run_job,
    handler,
    board_reader,
    host,
) -> None:
    """``content_hash`` does not cover part/footprint/value, so the
    record keys on a footprint digest alongside it: swapping a footprint
    on the same refdes must NOT replay the old run's poses."""
    footprints = [
        {
            "name": "OTHER-0805",
            "pads": [
                {"number": "1", "shape": "rect", "x": 0, "y": 0, "w": 0.8, "h": 0.5}
            ],
        }
    ]
    ref_id = seed_board("rr-fp", {**_CROSSED, "footprints": footprints})
    _run_once(handler, records, run_job, "rr-fp", ref_id)
    rec = _job_meta(records, ref_id)["run_record"]
    assert rec["footprint_digest"] == run_record.footprint_fingerprint(
        board_reader(ref_id).pcb_graph(ref_id)
    )
    with edit_design(host, "rr-fp") as saved:
        next(c for c in saved.board["components"] if c["refdes"] == "A")[
            "footprint"
        ] = "OTHER-0805"
    body = _place(handler, "rr-fp")
    assert "replayed run" not in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 2, (
        "a footprint swap must cost the hit, not replay the old poses"
    )


def test_refused_run_replays_as_a_refusal(
    records, seed_board, run_job, handler, design, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref_id = seed_board("rr-refused", _CROSSED)
    real_optimize = pcb_place.optimize

    def _collapse(ir: Any, config: Any) -> Any:
        result = real_optimize(ir, config)
        ir.inst_x[:] = ir.inst_x[0]
        ir.inst_y[:] = ir.inst_y[0]
        return result

    monkeypatch.setattr(pcb_place, "optimize", _collapse)
    _run_once(handler, records, run_job, "rr-refused", ref_id)
    rec = _job_meta(records, ref_id)["run_record"]
    assert rec["outcome"] == "refused" and rec["result_digest"] is None
    before = _poses(design("rr-refused"))
    with pytest.raises(BadInput, match="replaying the verdict"):
        _place(handler, "rr-refused")
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 1, (
        "a refusal never mints a retry"
    )
    assert _poses(design("rr-refused")) == before, "a refusal writes no poses"


def test_placement_only_flag_and_replay_text(
    records,
    seed_board,
    run_job,
    handler,
) -> None:
    """A run with no route stage (the anneal always; topo without
    ``route=True``) records placement-only — replay says so."""
    ref_id = seed_board("rr-ponly", _CROSSED)
    _run_once(handler, records, run_job, "rr-ponly", ref_id)
    rec = _job_meta(records, ref_id)["run_record"]
    assert rec["placement_only"] is True
    body = _place(handler, "rr-ponly")
    assert "placement replayed; route not replayed" in body


def test_topo_route_failure_is_not_a_hit(
    records, seed_board, run_job, handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A topo run submitted with ``route=True`` is recorded ONLY once
    its route stage succeeds — a raised route fails the job but leaves
    no replayable record, so the resubmit mints a fresh run."""

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("route boom")

    monkeypatch.setattr(pcb_place, "_topo_route", _boom)
    ref_id = seed_board("rr-rfail", _CROSSED)
    _run_once(
        handler,
        records,
        run_job,
        "rr-rfail",
        ref_id,
        placer="topo",
        route=True,
        iters=50,
    )
    meta = _job_meta(records, ref_id)
    assert meta.get("run_record") is None, (
        "a route-failed run must not be recorded as a hit"
    )
    _place(handler, "rr-rfail", placer="topo", route=True, iters=50)
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 2


def test_topo_route_success_records_after_route(
    records, seed_board, run_job, handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``route=True`` run whose route stage succeeds lands the record
    — flagged NOT placement-only, so replay names the routed copper it
    did not restore rather than the placement-only caveat."""

    def _ok(*_a: Any, **_k: Any) -> Any:
        return "topo-route: ok\n", {"nets": 2}

    monkeypatch.setattr(pcb_place, "_topo_route", _ok)
    ref_id = seed_board("rr-rok", _CROSSED)
    _run_once(
        handler, records, run_job, "rr-rok", ref_id, placer="topo", route=True, iters=50
    )
    rec = _job_meta(records, ref_id)["run_record"]
    assert rec["placement_only"] is False
    body = _place(handler, "rr-rok", placer="topo", route=True, iters=50)
    assert "replayed run" in body
    assert "placement replayed; routed copper not restored, re-run route" in body
    assert len(records.recent_refs(["job"], parent_id=ref_id, limit=None)) == 1


def test_route_failure_pushes_no_via_names_endpoint_parts() -> None:
    """A no_via branch becomes ONE push row between its endpoint parts,
    along their centre line, sized by the via window (rule via dia +
    clearance)."""
    from types import SimpleNamespace

    from precis_pcb.job_types.pcb_place import _route_failure_pushes
    from precis_pcb.rules import NetRules

    piece = SimpleNamespace(
        net=0, branch=3, layer=0, points=((0.0, 0.0), (5.0, 0.0)), pin_a=10, pin_b=11
    )
    plan = SimpleNamespace(
        no_via=(3,),
        pieces=(piece,),
        guarded=(),
        crossings=(),
        unreachable=(),
        severed=(),
    )
    pin_part = np.arange(20, dtype=int) % 5  # pin 10 -> part 0, pin 11 -> part 1
    td = SimpleNamespace(pin_part=pin_part, net_name=("VBAT",))
    pose = np.zeros((5, 4))
    pose[0, :2] = (2.0, 2.0)
    pose[1, :2] = (12.0, 2.0)
    rules = {"VBAT": NetRules(track_width_mm=0.2, clearance_mm=0.15, via_dia_mm=0.6)}
    pushes = _route_failure_pushes(td, plan, pose, rules, 0.45)
    assert len(pushes) == 1
    p = pushes[0]
    assert (p.a, p.b) == (0, 1)
    assert p.axis == pytest.approx((10.0, 0.0))  # raw centre line; shove normalises
    assert p.sep_mm == pytest.approx(0.75)  # 0.6 dia + 0.15 clearance


def test_route_failure_pushes_guarded_names_closest_parts() -> None:
    """A guarded net's piece approaching a foreign net's piece becomes a
    push between the approach-END parts, along the closest-approach
    direction, sized by the anti-short veto's deficit."""
    from types import SimpleNamespace

    from precis_pcb.job_types.pcb_place import _route_failure_pushes
    from precis_pcb.rules import NetRules

    g_piece = SimpleNamespace(
        net=0, branch=0, layer=0, points=((0.0, 0.0), (5.0, 0.0)), pin_a=0, pin_b=1
    )
    f_piece = SimpleNamespace(
        net=1, branch=1, layer=0, points=((2.0, 0.3), (7.0, 0.3)), pin_a=2, pin_b=3
    )
    plan = SimpleNamespace(
        no_via=(),
        pieces=(g_piece, f_piece),
        guarded=(0,),
        crossings=(),
        unreachable=(),
        severed=(),
    )
    pin_part = np.array([0, 0, 1, 1], dtype=int)
    td = SimpleNamespace(pin_part=pin_part, net_name=("G", "F"))
    pose = np.zeros((2, 4))
    rules = {
        "G": NetRules(track_width_mm=0.2, clearance_mm=0.15),
        "F": NetRules(track_width_mm=0.2, clearance_mm=0.15),
    }
    pushes = _route_failure_pushes(td, plan, pose, rules, 0.45)
    assert len(pushes) == 1
    p = pushes[0]
    assert (p.a, p.b) == (0, 1)
    assert p.axis == pytest.approx((0.0, 0.3))  # raw approach vector; shove normalises
    # veto = (0.2+0.2)/2 + 0.15 = 0.35; dist 0.3 -> deficit 0.05 + 0.1 margin
    assert p.sep_mm == pytest.approx(0.15)


def test_route_failure_pushes_clean_plan_is_empty() -> None:
    """A clean plan builds no rows — the loop's zero-cost path."""
    from types import SimpleNamespace

    from precis_pcb.job_types.pcb_place import _route_failure_pushes

    plan = SimpleNamespace(
        no_via=(), pieces=(), guarded=(), crossings=(), unreachable=(), severed=()
    )
    td = SimpleNamespace(pin_part=np.zeros(4, dtype=int), net_name=())
    assert _route_failure_pushes(td, plan, np.zeros((1, 4)), {}, None) == []
