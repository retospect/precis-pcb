"""``view='raw'`` on a pcb ref renders the stored record.

The pcb case of precis-mcp's ``tests/test_raw_view_handler_kinds.py``, which
covers the kinds the core ships.
"""

from __future__ import annotations

from precis.store import Tag
from precis_pcb.handler import PcbHandler


def test_raw_renders_stored_record(handler: PcbHandler, records) -> None:
    kind = handler.spec.kind
    slug = "raw-view-fixture"
    title = "Raw view fixture"
    handler.put(id=slug, title=title, args={"meta": {"probe": "x"}})
    ref = records.get_ref(kind=kind, id=slug)
    records.add_tag(ref.id, Tag.open("raw-fixture-tag"))

    resp = handler.get(id=slug, view="raw")

    assert "raw" in handler.spec.views
    assert resp.result_count == 1
    assert resp.body.startswith(f"# raw {kind} {ref.public_id}\n")
    assert f"\ntitle:\n{title}\n" in resp.body
    assert "raw-fixture-tag" in resp.body
    assert '"probe": "x"' in resp.body
