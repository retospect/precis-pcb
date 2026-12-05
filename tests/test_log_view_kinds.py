"""``view='log'`` on a pcb ref serves its ``ref_events`` trail.

The pcb case of precis-mcp's ``tests/test_log_view_kinds.py``, which covers
the kinds the core ships: all of them route through
:func:`precis.handlers._event_log_render.render_event_log`.
"""

from __future__ import annotations

from precis.dispatch import Hub
from precis_pcb.handler import PcbHandler


def test_log_view_shows_event(hub: Hub) -> None:
    ref = hub.live_store.insert_ref(kind="pcb", slug="logpcb", title="pcb probe")
    handler = PcbHandler(hub=hub)
    hub.live_store.append_event(
        ref.id, source="probe", event="probe_evt", payload={"k": "v"}
    )
    assert "probe_evt" in handler.get(id="logpcb", view="log").body


def test_log_advertised() -> None:
    assert "log" in PcbHandler.spec.views
