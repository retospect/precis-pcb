"""gr495607: pcb ``view=`` near-misses — one reading runs, two readings refuse."""

from __future__ import annotations

import pytest

from precis.errors import BadInput
from precis_pcb.handler import PcbHandler

_DESIGN = {
    "components": [
        {"refdes": "R1", "label": "10k", "part": "C25804", "pins": [{"name": "1"}]},
    ],
    "nets": [{"name": "VCC"}],
    "connections": [{"net": "VCC", "refdes": "R1", "pin": "1"}],
}


@pytest.mark.parametrize("view", ["meta", "nets"])
def test_ambiguous_views_refuse_with_the_readings(
    handler: PcbHandler, view: str
) -> None:
    handler.put(id="viewboard", args=_DESIGN)
    with pytest.raises(BadInput, match="unknown pcb view") as exc:
        handler.get(id="viewboard", view=view)
    assert "omit view=" in (exc.value.next or "")
    assert "epro" in (exc.value.options or [])
