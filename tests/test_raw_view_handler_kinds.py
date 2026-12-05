"""``view='raw'`` on a pcb ref renders the stored record.

The pcb case of precis-mcp's ``tests/test_raw_view_handler_kinds.py``, which
covers the kinds the core ships.
"""

from __future__ import annotations

from precis.dispatch import Hub
from precis.store import Store, Tag
from precis_pcb.handler import PcbHandler


def test_raw_renders_stored_record(hub: Hub, store: Store) -> None:
    handler = PcbHandler(hub=hub)
    kind = handler.spec.kind
    slug = "raw-view-fixture"
    title = "Raw view fixture"
    ref = store.insert_ref(kind=kind, slug=slug, title=title, meta={"probe": "x"})
    store.add_tag(ref.id, Tag.open("raw-fixture-tag"))

    resp = handler.get(id=slug, view="raw")

    assert "raw" in handler.spec.views
    assert resp.result_count == 1
    assert resp.body.startswith(f"# raw {kind} {ref.public_id}\n")
    assert f"\ntitle:\n{title}\n" in resp.body
    assert "raw-fixture-tag" in resp.body
    assert '"probe": "x"' in resp.body
