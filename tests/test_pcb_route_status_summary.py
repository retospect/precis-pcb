"""gr451046 (second defect) -- the ``## route status: ...`` summary
``_pcb_board_meta`` computes must agree
net-for-net with ``pcb_route_status``
(the ``view='route-status'`` detail list). The summary used to count
``pcb_routes`` rows directly -- no join, no retired-net filter -- so it (a)
kept rows belonging to RETIRED nets (a generator re-apply produces these
routinely: "60 failed, 59 realized" == 119 rows on a real 62-net board) and
(b) omitted live nets with no route row at all (the sibling counts those as
``'unrouted'``). The fix drives the aggregate from ``pcb_nets`` with a LEFT
JOIN on routes and the same ``retired_at IS NULL`` filter the sibling uses.

Uses the same FAKE-generator injection route as
:mod:`tests.test_pcb_generator_reapply_nets` (monkeypatching
:func:`precis_pcb.generators.expand`) to retire a net through the real
store API -- a changed-params re-apply retires a generator's SOLELY-owned
net (see that module's ``test_solely_owned_net_is_retired_and_recreated``)
-- rather than hand-writing ``retired_at`` via SQL.
"""

from __future__ import annotations

from precis_pcb import (
    format_warm_start,
)


def test_format_warm_start_renders_match_cost_pairs_only() -> None:
    """gr491373: ``last_route.warm_start`` match entries render one line
    per role; the older per-refdes radial/distance rows carry no cost
    pair and render nothing."""
    assert format_warm_start(
        [
            {
                "role": "drv",
                "method": "match",
                "clients": 2,
                "cost_mm": 10.0,
                "prior_cost_mm": 41.23,
            },
            {"refdes": "U0", "method": "distance", "distance_mm": 3.5},
        ]
    ) == [
        "pin matching drv: 2 client(s), 41.23 mm as wired → "
        "10.00 mm matched (-31.23 mm)"
    ]
    assert format_warm_start(None) == []
