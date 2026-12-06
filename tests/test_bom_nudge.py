"""The BOM consolidation nudge (see precis-component-help): the
``## Consolidation`` footer on ``get(kind='component', view='bom')`` and
``get(kind='pcb', view='bom')`` — attribute-role grouping, the LLM-verdict
line, tool lines, ``kept-distinct`` suppression, house-set proposals and
the cross-design usage count. The verdict seam is stubbed throughout;
``precis.bom_nudge.ask_merge_verdict`` is resolved at call time so the
patch lands.
"""

from __future__ import annotations

from typing import Any

import pytest

from precis import bom_nudge
from precis.bom_nudge import MergeVerdict
from precis_pcb.handler import PcbHandler


@pytest.fixture(autouse=True)
def _stub_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test stubs the verdict — a real LLM call must never fire."""
    monkeypatch.setattr(
        bom_nudge,
        "ask_merge_verdict",
        lambda ctx: MergeVerdict(
            text="stub verdict: looks safe",
            inputs=list(ctx["inputs"]),
        ),
    )


# ── the pcb bom footer ───────────────────────────────────────────────


def _seed_parts(seed_parts) -> None:
    rows = [
        ("C101", "10kΩ"),
        ("C102", "12kΩ"),
        ("C103", "8.2kΩ"),
    ]
    seed_parts(
        [
            {
                "lcsc": lcsc,
                "package": "0603",
                "params": {
                    "_category": "Resistors / Chip Resistor - Surface Mount",
                    "Resistance": res,
                    "Power(Watts)": "0.1W",
                    "Tolerance": "±1%",
                },
                "description": f"chip resistor {res} 0603",
            }
            for lcsc, res in rows
        ]
    )


def _pcb_resistor_board(handler: PcbHandler, slug: str = "sensor") -> None:
    comps = []
    for i in range(4):
        comps.append(
            {
                "refdes": f"R{i + 1}",
                "label": "10k 0603",
                "part": "C101",
                "footprint": "0603",
                "pins": [{"name": "1"}, {"name": "2"}],
            }
        )
    for i, lcsc in enumerate(("C102", "C102", "C103")):
        comps.append(
            {
                "refdes": f"R{i + 5}",
                "label": ("12k 0603" if lcsc == "C102" else "8.2k 0603"),
                "part": lcsc,
                "footprint": "0603",
                "pins": [{"name": "1"}, {"name": "2"}],
            }
        )
    handler.put(id=slug, args={"components": comps})


class TestPcbBom:
    def test_pcb_bom_groups_by_jlcparts_class(
        self, seed_parts, handler: PcbHandler, tmp_path: Any
    ) -> None:
        _seed_parts(seed_parts)
        _pcb_resistor_board(handler)
        resp = handler.get(id="sensor", view="bom", args={"dir": str(tmp_path)})
        assert "## Consolidation" in resp.body
        line = next(ln for ln in resp.body.splitlines() if "resistors" in ln)
        assert "10k x4" in line and "12k x2" in line
        assert "propose 10k" in line
        # the exported CSV is untouched — the nudge is response-only
        csv = (tmp_path / "sensor-bom.csv").read_text(encoding="utf-8")
        assert "Consolidation" not in csv
        assert "10k" in csv

    def test_pcb_cross_design_usage(
        self, seed_parts, handler: PcbHandler, tmp_path: Any
    ) -> None:
        _seed_parts(seed_parts)
        _pcb_resistor_board(handler, "sensor-a")
        _pcb_resistor_board(handler, "sensor-b")
        resp = handler.get(id="sensor-a", view="bom", args={"dir": str(tmp_path)})
        assert "used in 1 other design" in resp.body
