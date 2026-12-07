"""``pcb_route`` is retired (gr515107, Reto 2026-10-25: the topological
router is the only router; the vector router was deleted, tag
``vroute-final``).

``put(kind='pcb', args={'op':'route'})`` refuses before any job is
minted — a stored ``pcb_routes`` history stays legible
(``view='route-status'``) and the only path to NEW routed copper is the
topo realiser's slice-5 stage: ``placer='topo'`` + ``route=True`` on the
place job (or ``pcb.local.route`` offline).
"""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis.workers.job_types import get_job_type, known_job_types
from precis_pcb import ROUTE_RETIRED_NEXT
from tests._pcb_outline import closed_outline
from tests.hintcheck import extract_hints, parse_hint


def _hinted_args(text: str) -> dict[str, Any]:
    """Arguments of the first call a text advertises, ``args`` folded in."""
    hints = extract_hints(text, whole_body=True)
    assert hints, f"no call advertised in: {text!r}"
    kwargs = parse_hint(hints[0])[1]
    return {**kwargs, **kwargs.get("args", {})}


_DESIGN = {
    "components": [
        {"refdes": "U1", "label": "mcu", "x": 0.0, "y": 0.0, "pins": [{"name": "1"}]},
        {"refdes": "R1", "label": "r", "x": 5.0, "y": 0.0, "pins": [{"name": "1"}]},
    ],
    "nets": [{"current": 0.001, "name": "N1", "class": "signal"}],
    "connections": [
        {"net": "N1", "refdes": "U1", "pin": "1"},
        {"net": "N1", "refdes": "R1", "pin": "1"},
    ],
    "features": [closed_outline()],
}


def test_op_route_refuses_with_next_and_mints_no_job(handler, records) -> None:
    handler.put(id="retired-route", args=_DESIGN)
    ref = records.get_ref(kind="pcb", id="retired-route")
    assert ref is not None

    with pytest.raises(BadInput, match="routing is retired") as exc:
        handler.put(id="retired-route", args={"op": "route"})
    next_text = str(exc.value.next)
    advertised = _hinted_args(next_text)
    assert advertised["op"] == "place"
    assert advertised["placer"] == "topo"
    assert advertised["route"] is True

    assert records.recent_refs(["job"], parent_id=ref.id, limit=None) == []


def test_route_retired_next_names_the_topo_place_route_call() -> None:
    """gr538473: the refusal's ``next=`` must name the live route path —
    an agent reading it finds ``placer='topo'`` + ``route=True``, not a
    dead end."""
    advertised = _hinted_args(ROUTE_RETIRED_NEXT)
    assert advertised["placer"] == "topo"
    assert advertised["route"] is True


def test_pcb_route_is_gone_from_the_job_type_registry() -> None:
    assert get_job_type("pcb_route") is None
    assert "pcb_route" not in known_job_types()


def test_op_place_returns_work(handler, records) -> None:
    from tests.host_fixtures import placement_work

    handler.put(id="retired-route", args=_DESIGN)
    ref = records.get_ref(kind="pcb", id="retired-route")
    assert ref is not None

    work = placement_work(handler.put(id="retired-route", args={"op": "place"}))
    assert work == {
        "design": ref.slug,
        "operation": "pcb_place",
        "params": {"pcb_ref_id": ref.id},
    }
    jobs = records.recent_refs(["job"], parent_id=ref.id, limit=None)
    assert jobs == []
