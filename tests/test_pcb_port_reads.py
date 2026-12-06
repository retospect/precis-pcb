"""Coverage of the read judge and its opt-in database recorder."""

import json
import os
from pathlib import Path

import pytest

from precis_pcb.handler import _VIEW_ALIASES
from tests.port_reads import CASES, dump


def test_every_view_and_alias_has_a_case():
    inventory = json.loads(
        Path(__file__).with_name("port_inventory.json").read_text(encoding="utf-8")
    )
    covered = {case.view for case in CASES}
    assert set(inventory["views"]) | set(_VIEW_ALIASES) <= covered


def test_case_names_are_unique():
    names = [case.name for case in CASES]
    assert len(names) == len(set(names))


_OUT = os.environ.get("PRECIS_PCB_JUDGE_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_JUDGE_OUT to an output directory",
)
def test_the_judge_is_recorded(store):
    dump(store, Path(os.environ["PRECIS_PCB_JUDGE_OUT"]))
