"""Conditional mechanical/environment review uses the tapeout ledger (gr519925).

The DB tests exercise shipped sync, assignments, handler dispatch and persisted
verdicts. Only the model call is faked, as in test_pcb_review_job.
"""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis.handlers.checklist import ChecklistHandler
from precis.jobs.checklist_sync import (
    check_drift,
    load_checklist_file,
    sync_all,
)
from precis.store import Store
from precis.workers.auto_check_evaluators import checklist_clean
from precis_pcb import review
from precis_pcb.checklist_bridge import mech_env_applies
from precis_pcb.checklists import checklists_dir
from tests.host_fixtures import edit_design
from tests.test_pcb_review_job import _review_batch

_CHECKLIST = "pcb-mech-env"
_ITEMS = {
    "bend-zones-clear",
    "stiffeners-support-loads",
    "coverlay-clearances",
    "coating-keepoff",
    "post-coating-access",
    "mounting-strain-relief",
    "operating-temperature",
    "condensation-ingress",
}
_YAML = checklists_dir() / "pcb-mech-env.yaml"


@pytest.fixture
def mech_board(
    host,
    seed_board,
) -> int:
    ref_id = seed_board("mech-board", _review_batch())
    with edit_design(host, "mech-board") as saved:
        saved.board_meta = {
            **(saved.board_meta or {}),
            "flex": True,
            "coating": "parylene",
        }
    return ref_id


@pytest.mark.parametrize(
    "design, applies",
    [
        ({"board": None}, False),
        ({"board": {"meta": {}}}, False),
        ({"board": {"meta": {"process": "rigid-4layer-35um"}}}, False),
        ({"board": {"meta": {"coating": "none"}}}, False),
        ({"board": {"meta": {"enclosure": False}}}, False),
        ({"board": {"meta": {"environment": "indoor"}}}, False),
        ({"board": {"meta": {"process": "flex-2layer-35um"}}}, True),
        ({"board": {"meta": {"flex": True, "coating": "parylene"}}}, True),
        ({"board": {"meta": {"enclosure": "sealed"}}}, True),
        ({"board": {"meta": {"environment": "outdoor, wet"}}}, True),
        ({"board": {"meta": {"outdoor": True}}}, True),
        ({"board": {"meta": {"wet": True}}}, True),
        # Fallback declarations are presence-based, including incomplete ones.
        ({"board": {"meta": {"coating": None}}}, True),
        (
            {"board": {"meta": {}}, "features": [{"ftype": "bend_zone"}]},
            True,
        ),
        (
            {"board": {"meta": {}}, "features": [{"ftype": "stiffener"}]},
            True,
        ),
        (
            {"board": {"meta": {}}, "features": [{"ftype": "coverlay_opening"}]},
            True,
        ),
        (
            {"board": {"meta": {}}, "features": [{"ftype": "tape_mask"}]},
            True,
        ),
    ],
)
def test_mech_env_declarations(design: dict[str, Any], applies: bool) -> None:
    assert mech_env_applies(design) is applies


def test_put_coating_assigns_mechanical_review_and_merges_meta(
    records,
    board_reader,
    handler,
    host,
    design,
) -> None:
    """gr524298: the public batch writes board metadata, not just ref metadata."""
    handler.put(id="coated-board", args={"meta": {"spec": "retain me"}})
    ref = records.get_ref(kind="pcb", id="coated-board")
    assert ref is not None
    with edit_design(host, "coated-board") as saved:
        saved.order = {"jlc_order": {"order_id": "saved"}}

    handler.put(id="coated-board", args={"meta": {"coating": "parylene"}})
    graph = board_reader(ref.id).pcb_load(ref.id)
    assert graph["board"]["meta"]["coating"] == "parylene"
    assert mech_env_applies(graph)
    assigned = records.checklist_assignments_for_target(ref.id, target_kind="pcb")
    assert _CHECKLIST in {row["name"] for row in assigned}

    handler.put(
        id="coated-board",
        args={"meta": {"enclosure": "sealed", "environment": "outdoor"}},
    )
    meta = board_reader(ref.id).pcb_load(ref.id)["board"]["meta"]
    assert meta["coating"] == "parylene"
    assert meta["enclosure"] == "sealed"
    assert meta["environment"] == "outdoor"
    assert meta["jlc_order"] == {"order_id": "saved"}
    refreshed = records.get_ref(kind="pcb", id="coated-board")
    assert (
        refreshed is not None
        and design("coated-board").board["meta"]["spec"] == "retain me"
    )


def test_put_plain_indoor_board_has_no_mechanical_review(
    records,
    board_reader,
    handler,
) -> None:
    neutral = {"coating": "none", "enclosure": False, "environment": "indoor"}
    handler.put(id="indoor-board", args={"meta": neutral})
    ref = records.get_ref(kind="pcb", id="indoor-board")
    assert ref is not None
    graph = board_reader(ref.id).pcb_load(ref.id)
    assert all(graph["board"]["meta"][key] == value for key, value in neutral.items())
    assert not mech_env_applies(graph)
    assigned = records.checklist_assignments_for_target(ref.id, target_kind="pcb")
    names = {row["name"] for row in assigned}
    assert "pcb-tapeout" in names and _CHECKLIST not in names


@pytest.mark.parametrize(
    "key, value, vocabulary",
    [
        (
            "coating",
            "unknown-coating",
            ("none", "parylene", "conformal-acrylic", "conformal-silicone", "potting"),
        ),
        ("coating", None, ("none", "parylene")),
        ("coating", ["parylene"], ("none", "parylene")),
        ("environment", "space", ("indoor", "outdoor", "wet", "submerged")),
        ("environment", True, ("indoor", "outdoor", "wet", "submerged")),
        ("enclosure", 1, ("enclosure",)),
        ("enclosure", " ", ("enclosure",)),
        ("enclosure", "x" * 121, ("120",)),
    ],
)
def test_put_invalid_environment_meta_refuses_without_writing(
    records, handler, design, key: str, value: Any, vocabulary: tuple[str, ...]
) -> None:
    handler.put(
        id="existing-board", title="Original", args={"meta": {"coating": "none"}}
    )
    original = records.get_ref(kind="pcb", id="existing-board")
    assert original is not None
    before = design("existing-board")
    for slug in ("existing-board", "invalid-new-board"):
        with pytest.raises(BadInput, match=key) as exc:
            handler.put(id=slug, title="Must not persist", args={"meta": {key: value}})
        assert exc.value.next
        assert all(word in str(exc.value.next) for word in vocabulary)
    assert records.get_ref(kind="pcb", id="invalid-new-board") is None
    after_ref = records.get_ref(kind="pcb", id="existing-board")
    assert after_ref is not None and after_ref.title == "Original"
    assert after_ref.meta == original.meta
    assert design("existing-board") == before


@pytest.mark.parametrize(
    "meta",
    [
        {"coating": "conformal-acrylic"},
        {"coating": "conformal-silicone"},
        {"coating": "potting"},
        {"environment": "wet"},
        {"environment": "submerged"},
        {"enclosure": True},
    ],
)
def test_put_supported_environment_meta(
    records, board_reader, handler, meta: dict[str, Any]
) -> None:
    handler.put(id="declared-environment", args={"meta": meta})
    ref = records.get_ref(kind="pcb", id="declared-environment")
    assert ref is not None
    graph = board_reader(ref.id).pcb_load(ref.id)
    assert all(graph["board"]["meta"][key] == value for key, value in meta.items())
    assert mech_env_applies(graph)


def test_shipped_checklist_has_all_eight_judgment_items() -> None:
    checklist = load_checklist_file(_YAML)
    assert checklist.name == _CHECKLIST
    assert checklist.default_for == ("pcb",)
    assert {item["name"] for item in checklist.items} == _ITEMS
    assert len(checklist.items) == len(_ITEMS)
    assert all(item["decidability"] == "judgment" for item in checklist.items)
    assert all(item["prevents"].strip() for item in checklist.items)
    coverlay = next(i for i in checklist.items if i["name"] == "coverlay-clearances")
    assert "0.1" in coverlay["body"] and "0.15" in coverlay["body"]


@pytest.mark.db_only(reason="core checklist sync locks and reads app_state by SQL")
def test_shipped_sync_is_idempotent(store: Store) -> None:
    assert sync_all(store, src_dir=checklists_dir())["status"] == "ok"
    checklist = store.checklist_get(_CHECKLIST)
    assert checklist is not None
    assert checklist["origin"] == "shipped"
    before = store.checklist_items_current(checklist["id"])
    assert len(before) == 8
    assert all(item["origin"] == "shipped" for item in before)
    assert sync_all(store, src_dir=checklists_dir())["status"] == "ok"
    assert store.checklist_items_current(checklist["id"]) == before
    assert check_drift(store, src_dir=checklists_dir()) == []


@pytest.mark.usefixtures("host_hooks")
def test_assignment_and_review_queue_exclude_plain_rigid_board(
    records, job_reader, handler, seed_board, mech_board: int
) -> None:
    plain = seed_board("rigid-board", _review_batch())
    checklist_handler = ChecklistHandler(hub=handler.hub)
    for ref_id, slug, applies in [
        (mech_board, "mech-board", True),
        (plain, "rigid-board", False),
    ]:
        assigned = records.checklist_assignments_for_target(ref_id, target_kind="pcb")
        names = {row["name"] for row in assigned}
        assert (_CHECKLIST in names) is applies
        assert "pcb-tapeout" in names
        listing = checklist_handler.get(target=f"pcb:{slug}").body
        assert (_CHECKLIST in listing) is applies
        detail = checklist_handler.get(id=_CHECKLIST, target=f"pcb:{slug}").body
        assert ("no checklist assigned" not in detail) is applies
        queued_names = {st.name for st in review.queue(job_reader(ref_id), ref_id).todo}
        assert queued_names & _ITEMS == (_ITEMS if applies else set())


@pytest.mark.usefixtures("host_hooks")
def test_explicit_assignment_still_works_on_rigid_board(
    job_reader, handler, seed_board, mech_board: int
) -> None:
    plain = seed_board("rigid-board", _review_batch())
    checklist_handler = ChecklistHandler(hub=handler.hub)
    checklist_handler.edit(id=_CHECKLIST, op="assign", target="pcb:rigid-board")
    assert {st.name for st in review.queue(job_reader(plain), plain).todo} >= _ITEMS
    assert (
        "no checklist assigned"
        not in checklist_handler.get(id=_CHECKLIST, target="pcb:rigid-board").body
    )


@pytest.mark.parametrize("declaration", ["process", "tape_mask"])
def test_stored_flex_process_and_coating_geometry_assign_checklist(
    host, records, job_reader, handler, seed_board, mech_board: int, declaration: str
) -> None:
    ref_id = seed_board("declared-board", _review_batch())
    if declaration == "process":
        with edit_design(host, "declared-board") as saved:
            saved.board_meta = {
                **(saved.board_meta or {}),
                "process": "flex-4layer-35um",
            }
    else:
        handler.put(
            id="declared-board",
            args={
                "features": [
                    {
                        "ftype": "tape_mask",
                        "layer": "top",
                        "geom": {
                            "polygon": [[0, 0], [2, 0], [2, 2], [0, 2]],
                            "kind": "parylene",
                        },
                    }
                ]
            },
        )
    assigned = records.checklist_assignments_for_target(ref_id, target_kind="pcb")
    assert _CHECKLIST in {row["name"] for row in assigned}
    assert {st.name for st in review.queue(job_reader(ref_id), ref_id).todo} >= _ITEMS


@pytest.mark.usefixtures("host_hooks")
def test_unassigned_rigid_board_cannot_reuse_old_clean_verdicts(
    records, handler, seed_board, mech_board: int
) -> None:
    seed_board("rigid-board", _review_batch())
    checklist_handler = ChecklistHandler(hub=handler.hub)
    checklist_handler.edit(id=_CHECKLIST, op="assign", target="pcb:rigid-board")
    for item in sorted(_ITEMS):
        checklist_handler.edit(
            id=_CHECKLIST,
            op="verdict",
            target="pcb:rigid-board",
            item=item,
            verdict="n/a",
            evidence={"reason": "plain indoor rigid board"},
        )
    spec = {
        "type": "checklist_clean",
        "checklist": _CHECKLIST,
        "target": "pcb:rigid-board",
    }
    assert checklist_clean.evaluate(records, spec) is True
    checklist_handler.edit(id=_CHECKLIST, op="unassign", target="pcb:rigid-board")
    assert checklist_clean.evaluate(records, spec) is None


@pytest.mark.usefixtures("host_hooks")
def test_op_review_and_job_record_every_mechanical_item_once(
    records,
    job_reader,
    handler,
    review_job,
    model_answer,
    mech_board: int,
) -> None:
    model = model_answer(
        {
            "verdict": "not_checkable",
            "reason": "not checkable (gr520329): required geometry is absent",
            "quote": "",
            "anchors": ["R1"],
            "inputs": [],
        },
    )
    # The named-item route must find an item outside pcb-tapeout.
    assert (
        "enqueued"
        in handler.put(
            id="mech-board", args={"op": "review", "item": "post-coating-access"}
        ).body
    )
    assert (
        "enqueued"
        in handler.put(id="mech-board", args={"op": "review", "page_size": 60}).body
    )
    summaries, failures = review_job(mech_board, limit=60)
    assert not failures
    checklist = records.checklist_get(_CHECKLIST)
    assert checklist is not None
    verdicts = records.checklist_verdicts_latest_for_target(
        target_ref_id=mech_board, checklist_id=checklist["id"]
    )
    assert set(verdicts) == _ITEMS
    for name, verdict in verdicts.items():
        assert verdict["verdict"] == "not checkable", name
        assert "not checkable (gr520329)" in verdict["evidence"]["reason"]
        assert verdict["origin"] == "machine"
        assert verdict["checked_by"] == "pcb_review"
        assert not verdict["anchors"]
        assert "pcb:mech-env" in verdict["inputs"]
    assert all(name in "\n".join(summaries) for name in _ITEMS)
    assert not review.queue(job_reader(mech_board), mech_board).todo
    calls = model.calls
    repeated, failures = review_job(mech_board, limit=60)
    assert not failures
    assert "nothing to review" in repeated[0]
    assert model.calls == calls
    assert (
        "nothing to review"
        in handler.put(
            id="mech-board", args={"op": "review", "item": "post-coating-access"}
        ).body
    )


def test_unsupported_geometry_cannot_silently_pass(
    job_reader,
    review_job,
    model_answer,
    mech_board: int,
) -> None:
    model_answer(
        {
            "verdict": "pass",
            "reason": "looks fine",
            "quote": "R1 is present",
            "anchors": ["R1"],
            "inputs": [],
        },
    )
    summaries, failures = review_job(mech_board, item="mounting-strain-relief")
    assert not failures
    status = next(
        st
        for st in review.queue(job_reader(mech_board), mech_board).statuses
        if st.name == "mounting-strain-relief"
    )
    assert status.status == "not checkable"
    assert "not checkable (gr520329)" in status.evidence["reason"]
    assert "not checkable (gr520329)" in summaries[0]


def test_operating_temperature_needs_facts_even_for_generic_passive(
    host,
    job_reader,
    review_job,
    model_answer,
    seed_board,
) -> None:
    number = seed_board(
        "passive-temperature",
        dict(
            components=[
                {
                    "refdes": "R1",
                    "label": "10k",
                    "footprint": "0402",
                    "pins": [{"name": "1"}, {"name": "2"}],
                }
            ],
            nets=[{"name": "VCC"}, {"name": "GND"}],
            connections=[
                {"net": "VCC", "refdes": "R1", "pin": "1"},
                {"net": "GND", "refdes": "R1", "pin": "2"},
            ],
            # gr524240: a partless component's `footprint` is a reference to
            # a row this board carries — R1's '0402' must be authored here.
            footprints=[
                {
                    "name": "0402",
                    "pads": [
                        {
                            "pin": "1",
                            "shape": "rect",
                            "x": -0.5,
                            "y": 0.0,
                            "w": 0.8,
                            "h": 0.9,
                        },
                        {
                            "pin": "2",
                            "shape": "rect",
                            "x": 0.5,
                            "y": 0.0,
                            "w": 0.8,
                            "h": 0.9,
                        },
                    ],
                }
            ],
        ),
    )
    with edit_design(host, "passive-temperature") as saved:
        saved.board_meta = {
            **(saved.board_meta or {}),
            "environment": {"max_c": 85},
        }
    model_answer(
        {
            "verdict": "pass",
            "reason": "generic passive",
            "quote": "R1: 10k 0402",
            "anchors": ["R1"],
            "inputs": [],
        },
    )
    _, failures = review_job(number, item="operating-temperature")
    assert not failures
    status = next(
        st
        for st in review.queue(job_reader(number), number).statuses
        if st.name == "operating-temperature"
    )
    assert status.status == "not checkable"
    assert "R1" in status.evidence["reason"]
    assert "no datasheet facts" in status.evidence["reason"]


def test_environment_and_fab_features_invalidate_mechanical_verdicts(
    host,
    job_reader,
    handler,
    review_job,
    model_answer,
    mech_board: int,
) -> None:
    model_answer(
        {
            "verdict": "not_checkable",
            "reason": "not checkable (gr520329): no assembly geometry",
            "anchors": ["R1"],
            "inputs": [],
        },
    )
    item = "mounting-strain-relief"
    review_job(mech_board, item=item)
    assert not review.queue(job_reader(mech_board), mech_board, item=item).todo
    with edit_design(host, "mech-board") as saved:
        saved.board_meta = {
            **(saved.board_meta or {}),
            "environment": {"max_c": 85},
        }
    changed = review.queue(job_reader(mech_board), mech_board, item=item).todo
    assert len(changed) == 1 and changed[0].status.startswith("stale")
    review_job(mech_board, item=item)
    assert not review.queue(job_reader(mech_board), mech_board, item=item).todo
    # pcb_graph omits feature geometry: the mechanical input must still move.
    handler.put(
        id="mech-board",
        args={
            "features": [
                {
                    "ftype": "tape_mask",
                    "layer": "top",
                    "geom": {
                        "polygon": [[0, 0], [2, 0], [2, 2], [0, 2]],
                        "kind": "parylene",
                    },
                }
            ]
        },
    )
    changed = review.queue(job_reader(mech_board), mech_board, item=item).todo
    assert len(changed) == 1
    assert changed[0].status.startswith("stale (input changed: pcb:mech-env)")
