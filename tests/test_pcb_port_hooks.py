"""Inventory of class hooks and the opt-in database recorder."""

import inspect
import os
from pathlib import Path

import pytest

from precis_pcb.hooks import PcbKindHooks
from tests.port_hooks import HOOKS, LEFT_OUT, dump_hooks


def test_hook_inventory():
    assert len({c.name for c in HOOKS}) == len(HOOKS)
    methods = {
        name
        for name, method in vars(PcbKindHooks).items()
        if isinstance(method, staticmethod)
    }
    recorded = {case.hook for case in HOOKS}
    heads = {name.split(".")[0] for name in recorded}
    assert heads.isdisjoint(LEFT_OUT)
    assert all(LEFT_OUT.values())
    assert heads | LEFT_OUT.keys() == methods
    bridge = PcbKindHooks.checklist_bridge()
    assert {
        name
        for name, method in inspect.getmembers(bridge, callable)
        if not name.startswith("_")
    } == {
        name.split(".")[1] for name in recorded if name.startswith("checklist_bridge.")
    }
    assert set(PcbKindHooks.auto_check_evaluators()) == {
        name.split(".")[1]
        for name in recorded
        if name.startswith("auto_check_evaluators.")
    }


_OUT = os.environ.get("PRECIS_PCB_HOOKS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_HOOKS_OUT to an output directory",
)
def test_the_hooks_are_recorded(store):
    dump_hooks(store, Path(os.environ["PRECIS_PCB_HOOKS_OUT"]))
