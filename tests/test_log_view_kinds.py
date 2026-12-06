"""The PCB handler advertises its log view."""

from __future__ import annotations

from precis_pcb.handler import PcbHandler


def test_log_advertised() -> None:
    assert "log" in PcbHandler.spec.views
