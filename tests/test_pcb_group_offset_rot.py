"""``group_offset.rot`` accepts the angle forms of the units layer
(precis-mcp's docs/backlog/pose-vector-units.md). The test came from
precis-mcp's ``tests/test_units_display.py``, where it sat among the se
tests."""

from __future__ import annotations

import pytest

from precis_pcb.ir import _offset_rot


def test_group_offset_rot_unit_forms() -> None:
    assert _offset_rot(90) == 90.0
    assert _offset_rot("90deg") == 90.0
    assert _offset_rot("90") == 90.0
    assert _offset_rot("1.5708 rad") == pytest.approx(90.0, rel=1e-3)
    # Malformed input still degrades to 0, never raises.
    assert _offset_rot("junk") == 0.0
    assert _offset_rot(None) == 0.0
