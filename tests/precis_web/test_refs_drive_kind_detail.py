"""Drive click-through for the pcb kind: its browse surface is Drive, and
the generic detail link ``/refs/pcb/<id>`` lands on the workbench.

The pcb cases of precis-mcp's ``tests/precis_web/test_refs_drive_kind_detail.py``
(which keeps ``component`` and ``material``). ``/refs/pcb/<id>`` answers 303
to ``/pcb/<slug>``, like ``structure``.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")


from precis_web.item_view import ItemPresenter
from precis_web.routes.refs import _CONSOLIDATED_KINDS


def test_drive_row_links_pcb_workbench_not_generic_refs() -> None:
    """The Drive row itself points straight at ``/pcb/<slug>`` — no hop."""

    class _Ref:
        kind = "pcb"
        id = 345846
        slug = "unicycle-c1"
        title = "a board"

    assert ItemPresenter("pcb").open_url(_Ref()) == "/pcb/unicycle-c1"


def test_refs_pcb_detail_redirects_to_workbench(web_client, handler, host):
    """Every other surface's generic ``/refs/pcb/<id>`` fallback lands on
    the workbench too, rather than 400ing."""
    handler.put(
        id="refs_redir_board",
        args={
            "components": [
                {"refdes": "R1", "label": "RES-0402-10k", "pins": [{"name": "1"}]}
            ],
            "nets": [{"name": "SIG"}],
            "connections": [{"net": "SIG", "refdes": "R1", "pin": "1"}],
        },
    )
    number = host.documents().thing("refs_redir_board")
    r = web_client.get(f"/refs/pcb/{number}", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/pcb/refs_redir_board"


def test_refs_list_route_folds_for_the_newly_browsable_kinds(web_client):
    """Making the kinds browsable keeps their ``/refs/<kind>`` route live —
    it folds to the Drive kind facet (gr664412: the quest dashboard's
    servers-lite chips used to link the now-retired list)."""
    for kind in ("pcb",):
        resp = web_client.get(f"/refs/{kind}", follow_redirects=False)
        assert resp.status_code in (302, 307, 308)
        assert resp.headers["location"] == f"/drive?k={kind}&folder=%2A&submitted=1"


def test_drive_kinds_stay_out_of_the_consolidated_browser() -> None:
    """Detail-only: a browsable pcb must not add a second browse grid
    beside Drive's own kind facet."""
    for kind in ("pcb",):
        assert kind not in _CONSOLIDATED_KINDS
