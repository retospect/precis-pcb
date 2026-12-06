"""Repeating the SAME ``put(kind='pcb', args={'op': ...})`` is a no-op
(gr266041 follow-up): the enqueued ops collapse onto one job, and every
inline op that writes state leaves every design document and the head
untouched on its second identical call.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests._pcb_outline import closed_outline

_DESIGN: dict[str, Any] = {
    "features": [closed_outline()],
    "components": [
        {"refdes": "A", "label": "ic", "x": 0.0, "y": 0.0, "pins": [{"name": "1"}]},
        {"refdes": "B", "label": "ic", "x": 2.0, "y": 2.0, "pins": [{"name": "1"}]},
    ],
    "nets": [
        {"name": "N1", "class": "signal", "current": 0.001},
        {"name": "GND", "class": "gnd", "current": 0.001},
    ],
    "connections": [
        {"net": "N1", "refdes": "A", "pin": "1"},
        {"net": "N1", "refdes": "B", "pin": "1"},
    ],
}

_STACKUP = [
    {"name": "F.Cu", "role": "signal"},
    {"name": "In1.Cu", "role": "plane", "plane_net": "GND"},
    {"name": "In2.Cu", "role": "signal"},
    {"name": "B.Cu", "role": "signal"},
]


def test_enqueued_op_twice_is_one_job(
    handler, seed_board, records, design, host_snapshot
):
    slug = "idem2-place"
    number = seed_board(slug, _DESIGN)
    before = design(slug)
    first = handler.put(id=slug, args={"op": "place"})
    assert design(slug).stored == before.stored
    (job,) = records.recent_refs(["job"], parent_id=number, limit=None)
    assert f"created job ref_id={job.id} " in first.body
    after_first = host_snapshot()
    second = handler.put(id=slug, args={"op": "place"})
    assert f"existing job ref_id={job.id} " in second.body
    assert host_snapshot() == after_first

    # A title edit changes the design revision but leaves placement inputs alone.
    handler.put(id=slug, title="New title")
    assert design(slug).revision() != before.revision()
    assert (
        f"existing job ref_id={job.id} "
        in handler.put(id=slug, args={"op": "place"}).body
    )
    changed = handler.put(id=slug, args={"op": "place", "seed": 42})
    assert "created job ref_id=" in changed.body
    assert len(records.recent_refs(["job"], parent_id=number, limit=None)) == 2


_INLINE: list[tuple[str, dict[str, Any]]] = [
    ("move", {"refdes": "A", "x": 3.0, "y": 4.0, "rot": 90}),
    ("move", {"refdes": "A", "fixed": "xy"}),
    ("rip", {"net": "N1"}),
    ("pin_side", {"net": "N1", "a": "A.1", "b": "B.1", "side": 1}),
    ("plane_net", {"layer": "In1.Cu", "net": "GND"}),
    ("class_rules", {"name": "signal", "rules": {"clearance_mm": 0.2}}),
    ("phase", {"phase": "placed"}),
    ("pins", {"refdes": "A", "pins": [{"name": "1", "etype": "passive"}]}),
    ("stackup", {"layers": _STACKUP}),
    ("pin_rename", {"refdes": "A", "pin": "1", "to": "X1"}),
    ("pin_remove", {"refdes": "A", "pin": "1"}),
]


@pytest.mark.parametrize(
    ("op", "extra"), _INLINE, ids=[f"{o}-{i}" for i, (o, _) in enumerate(_INLINE)]
)
def test_inline_op_twice_changes_nothing(handler, seed_board, host_snapshot, op, extra):
    slug = f"idem2-inline-{op}"
    seed_board(slug, _DESIGN)
    args = {"op": op, **extra}
    handler.put(id=slug, args=args)
    after_first = host_snapshot()
    handler.put(id=slug, args=args)
    assert host_snapshot() == after_first


def test_repeat_move_without_history_writes_nothing(
    handler, host, seed_board, host_snapshot, monkeypatch
):
    docs = host.documents()
    monkeypatch.setattr(docs, "history", False)
    seed_board("no-history", _DESIGN)
    move = {"op": "move", "refdes": "A", "fixed": "xy"}
    handler.put(id="no-history", args=move)
    after_first = host_snapshot()
    monkeypatch.setattr(
        docs, "apply", lambda changes: pytest.fail("unexpected document write")
    )
    handler.put(id="no-history", args=move)
    assert host_snapshot() == after_first
