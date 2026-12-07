"""Slice-1b auto-check tests: evaluators, poll-pass, timeout path.

Three layers:

* the evaluator registry's write-time validator
  (``validate_auto_check_spec``) catches typos and bad timeout shapes;
* each evaluator's positive and negative case;
* the poll pass flips ``STATUS:done`` on a true verdict and
  ``STATUS:auto-timeout`` when the spec's ``timeout_at`` has passed.
"""

from __future__ import annotations

import pytest

from precis.errors import BadInput
from precis_pcb import catalog as pcb_catalog
from precis_pcb.auto_check import placement_legal, route_complete
from tests.host_fixtures import edit_design

# ── placement_legal / route_complete (pcb-guided-place-route Slice 10) ────


def _seed_pcb(seed_board, slug: str) -> int:
    return seed_board(
        slug,
        {
            "components": [
                {
                    "refdes": "U1",
                    "label": "mcu",
                    "part": "C001",
                    "x": 0.0,
                    "y": 0.0,
                    "pins": [{"name": "1"}],
                },
                {
                    "refdes": "R1",
                    "label": "r",
                    "part": "C002",
                    "x": 5.0,
                    "y": 0.0,
                    "pins": [{"name": "1"}],
                },
            ],
            "nets": [{"name": "N1"}],
            "connections": [
                {"net": "N1", "refdes": "U1", "pin": "1"},
                {"net": "N1", "refdes": "R1", "pin": "1"},
            ],
        },
    )


def test_placement_legal_missing_pcb_spec_rejected(host) -> None:
    with pytest.raises(BadInput, match="needs a pcb design"):
        placement_legal.for_host(host)(None, {})  # type: ignore[arg-type]


def test_placement_legal_false_on_courtyard_overlap(
    seed_board,
    host,
    records,
) -> None:
    # Both parts sit at x=0/x=5 with a courtyard box wide enough to overlap.
    for number in ("C001", "C002"):
        pcb_catalog.put_footprint(
            host.documents(),
            number,
            {
                "pads": [
                    {"number": "1", "shape": "rect", "x": 0, "y": 0, "w": 0.5, "h": 0.5}
                ],
                "courtyard": {"bbox": [-3, -3, 3, 3]},
            },
        )
    ref_id = _seed_pcb(seed_board, "gate-overlap")
    assert placement_legal.for_host(host)(records, {"pcb": "gate-overlap"}) is False
    # Ref-id addressing works too.
    assert placement_legal.for_host(host)(records, {"pcb": ref_id}) is False


def test_placement_legal_false_outside_outline(
    seed_board,
    host,
    records,
) -> None:
    for number in ("C001", "C002"):
        pcb_catalog.put_footprint(
            host.documents(),
            number,
            {
                "pads": [
                    {"number": "1", "shape": "rect", "x": 0, "y": 0, "w": 0.5, "h": 0.5}
                ],
                "courtyard": {"bbox": [-1, -1, 1, 1]},
            },
        )
    _seed_pcb(seed_board, "gate-outline")
    with edit_design(host, "gate-outline") as board:
        board.board["features"] = [
            {"ftype": "outline", "geom": {"path": [[-2, -2], [2, -2], [2, 2], [-2, 2]]}}
        ]
    # R1 sits at x=5, well outside the drawn [-2,2]x[-2,2] outline.
    assert placement_legal.for_host(host)(records, {"pcb": "gate-outline"}) is False


def test_route_complete_missing_pcb_spec_rejected(host) -> None:
    with pytest.raises(BadInput, match="needs a pcb design"):
        route_complete.for_host(host)(None, {})  # type: ignore[arg-type]
