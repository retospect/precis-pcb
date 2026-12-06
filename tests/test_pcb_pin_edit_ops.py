"""gr495291: pad numbers given as connection pins, and the way out for a
pin declared under the wrong name.

A connection ``{refdes:'U1', pin:'1'}`` on a part whose cached footprint
numbers its pads used to mint a ghost pin ``'1'`` at a synthesized bound,
and nothing could remove it short of deleting the design. A pad number is
now wired to that pad's pin name; ``op='pin_rename'`` and
``op='pin_remove'`` fix a pin already declared wrong.
"""

from __future__ import annotations

from typing import Any

import pytest

from precis.errors import BadInput
from precis_pcb.handler import PcbHandler

from .test_pcb_declared_pins import _mini_design


def _pins(design, slug, refdes):
    board = design(slug).board
    component = next(c for c in board["components"] if c["refdes"] == refdes)
    nets = {c["pin"]: c["net"] for c in board["connections"] if c["refdes"] == refdes}
    return {p["name"]: nets.get(p["name"]) for p in component["pins"]}


def _design_with(connections: list[dict[str, Any]]) -> dict[str, Any]:
    args = _mini_design()
    args["nets"].append({"name": "AUXNET"})
    args["connections"] = [
        c for c in args["connections"] if c["net"] != "SIG"
    ] + connections
    return args


def test_pad_number_pin_wires_the_pads_pin_name(handler: PcbHandler, design) -> None:
    """MINI8 pad 1 is SIG: ``U1.1`` lands on pin SIG, no ghost pin '1'."""
    out = handler.put(
        id="pin-padnum",
        args=_design_with(
            [
                {"net": "SIG", "refdes": "U1", "pin": "1"},
                {"net": "SIG", "refdes": "U2", "pin": "SIG"},
            ]
        ),
    ).body
    assert "U1.1 -> SIG" in out, out
    pins = _pins(design, "pin-padnum", "U1")
    assert "1" not in pins, pins
    assert pins["SIG"] == "SIG"


def test_pin_name_is_never_remapped(handler: PcbHandler, design) -> None:
    """A pin that is a footprint pin name wires by name, as before."""
    out = handler.put(id="pin-byname", args=_mini_design()).body
    assert "pad numbers" not in out
    assert _pins(design, "pin-byname", "U1")["SIG"] == "SIG"


def test_pin_remove_drops_a_ghost_pin_and_its_connection(
    handler: PcbHandler, design
) -> None:
    handler.put(
        id="pin-ghost",
        args=_design_with([{"net": "AUXNET", "refdes": "U1", "pin": "BOGUS"}]),
    )
    assert _pins(design, "pin-ghost", "U1")["BOGUS"] == "AUXNET"
    out = handler.put(
        id="pin-ghost", args={"op": "pin_remove", "refdes": "U1", "pin": "BOGUS"}
    ).body
    assert "pin BOGUS removed, its connection to AUXNET dropped" in out, out
    assert "BOGUS" not in _pins(design, "pin-ghost", "U1")
    again = handler.put(
        id="pin-ghost", args={"op": "pin_remove", "refdes": "U1", "pin": "BOGUS"}
    ).body
    assert "no change" in again


def test_pin_rename_keeps_the_connection(handler: PcbHandler, design) -> None:
    handler.put(
        id="pin-rename",
        args=_design_with([{"net": "AUXNET", "refdes": "U1", "pin": "BOGUS"}]),
    )
    args = {"op": "pin_rename", "refdes": "U1", "pin": "BOGUS", "to": "BOGUS2"}
    out = handler.put(id="pin-rename", args=args).body
    assert "renamed to BOGUS2 (net AUXNET)" in out, out
    pins = _pins(design, "pin-rename", "U1")
    assert "BOGUS" not in pins and pins["BOGUS2"] == "AUXNET"
    assert "no change" in handler.put(id="pin-rename", args=args).body


@pytest.mark.parametrize("op", ["pin_rename", "pin_remove"])
def test_pin_edit_ops_need_their_args(handler: PcbHandler, op: str) -> None:
    handler.put(id=f"pin-args-{op}", args=_mini_design())
    with pytest.raises(BadInput) as exc:
        handler.put(id=f"pin-args-{op}", args={"op": op, "refdes": "U1"})
    assert exc.value.next
