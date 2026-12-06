"""Cases and expected differences for the recorded design writes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from precis.errors import PrecisError
from precis_pcb.handler import PcbHandler


@dataclass(frozen=True)
class WriteCase:
    name: str
    design: str
    calls: tuple[dict[str, Any], ...]
    # Sequences contain only successful calls. Each refusal stands on its own.
    refused: bool = False


def _put(op: str, **args: Any) -> dict[str, Any]:
    return {"args": {"op": op, **args}}


WRITES = [
    # test_pcb_design_ops moves one pose. test_pcb_handler swaps two parts
    # together on _CROSSED and exercises the missing-instance refusal.
    WriteCase(
        "001-move-u1-check",
        "placed",
        (_put("move", refdes="U1", y=2.0), _put("check")),
    ),
    WriteCase(
        "002-move-swap",
        "crossed",
        (
            _put(
                "move",
                moves=[
                    {"refdes": "A", "x": 2.0, "y": 2.0},
                    {"refdes": "B", "x": 0.0, "y": 0.0},
                ],
            ),
        ),
    ),
    WriteCase(
        "003-move-unknown",
        "placed",
        (_put("move", refdes="NOPE", x=1.0),),
        refused=True,
    ),
    # test_pcb_locks assigns a whole plane and edits its priority. The
    # placed builder already assigned GND to In1.Cu through its stackup.
    WriteCase(
        "004-plane-net-assign",
        "placed",
        (_put("plane_net", layer="In2.Cu", net="VDD"),),
    ),
    WriteCase(
        "005-plane-net-priority",
        "placed",
        (_put("plane_net", layer="In1.Cu", net="GND", priority=3),),
    ),
    WriteCase(
        "006-plane-net-bad-priority",
        "placed",
        (_put("plane_net", layer="In1.Cu", net="GND", priority="hi"),),
        refused=True,
    ),
    # test_pcb_handler.test_op_class_rules_sets_rules and
    # test_op_class_rules_refuses_a_layer_the_stackup_does_not_route_on.
    WriteCase(
        "007-class-rules-clearance",
        "crossed",
        (_put("class_rules", name="signal", rules={"clearance_mm": 0.3}),),
    ),
    WriteCase(
        "008-class-rules-layers",
        "placed",
        (_put("class_rules", name="signal", rules={"layers": ["B.Cu"]}),),
    ),
    WriteCase(
        "009-class-rules-plane",
        "placed",
        (_put("class_rules", name="signal", rules={"layers": ["In1.Cu"]}),),
        refused=True,
    ),
    # test_pcb_profiles sets prototype, restores prod, and omits the argument.
    WriteCase(
        "010-profile-prototype", "placed", (_put("profile", profile="prototype"),)
    ),
    WriteCase(
        "011-profile-reset",
        "placed",
        (_put("profile", profile="prototype"), _put("profile", profile="prod")),
    ),
    WriteCase("012-profile-missing", "placed", (_put("profile"),), refused=True),
    # test_pcb_check_view claims fab (below, after a check), clears a claim,
    # and refuses an unknown phase. The routed builder starts with a claim.
    WriteCase("013-phase-clear", "routed", (_put("phase", phase=None),)),
    WriteCase(
        "014-phase-unknown", "placed", (_put("phase", phase="maybe"),), refused=True
    ),
    # test_pcb_design_ops checks after ripping real copper. test_pcb_handler
    # gets a successful no-op for a net with no route row. Only SIG has one.
    WriteCase(
        "015-rip-check-phase",
        "routed",
        (
            _put("rip", net="SIG"),
            _put("check", phase="routed", fresh=True),
            _put("phase", phase="fab"),
        ),
    ),
    WriteCase("016-rip-already-unrouted", "routed", (_put("rip", net="GND"),)),
    WriteCase("017-rip-missing", "routed", (_put("rip"),), refused=True),
    # test_pcb_check_view records a netlist run and reuses a current run.
    # An invalid phase is refused before a run can be written.
    WriteCase("018-check-netlist", "unplaced", (_put("check", phase="netlist"),)),
    WriteCase("019-check-reuse", "placed", (_put("check"),)),
    WriteCase(
        "020-check-bad-phase", "placed", (_put("check", phase="maybe"),), refused=True
    ),
    # test_pcb_handler.test_op_route_refuses_retired_before_the_datum_gate.
    WriteCase("021-route-retired", "placed", (_put("route"),), refused=True),
]


WRITE_LIVE_ONLY = dict.fromkeys(
    ("001-move-u1-check", "015-rip-check-phase", "018-check-netlist"),
    "The inline check reads pin assignments from job records with recent_refs.",
)
WRITE_OPEN: dict[tuple[str, int], str] = {}
# A fresh check has its own run id and clock (at and first_seen_at).
# A stale baseline prints table revision hashes on one side and document
# hashes on the other. Reusing the same run prints its age at read time.
WRITE_DIFFERS = {
    ("001-move-u1-check", 2): {"new_run", "baseline_revisions"},
    ("015-rip-check-phase", 2): {"new_run", "baseline_revisions"},
    ("015-rip-check-phase", 3): {"saved_run"},
    ("018-check-netlist", 1): {"new_run"},
    ("019-check-reuse", 1): {"age"},
}


def refusal_answer(exc: PrecisError) -> str:
    lines = [f"REFUSED {type(exc).__name__}: {exc.cause}"]
    nexts = [exc.next] if isinstance(exc.next, str) else exc.next or []
    lines.extend(f"next: {hint}" for hint in nexts)
    if exc.options:
        lines.append("options: " + ", ".join(exc.options))
    return "\n".join(lines)


def write_answer(
    handler: PcbHandler, slug: str | None, call: dict[str, Any], *, verb: str = "put"
) -> str:
    try:
        return getattr(handler, verb)(id=slug, **call).body
    except PrecisError as exc:
        return refusal_answer(exc)
