"""Coverage of the remaining writes and their opt-in database recorder."""

import json
import os
from collections import defaultdict
from pathlib import Path

import pytest

from tests.port_ops import LEFT_OUT, OPS, dump_ops
from tests.port_reads import DESIGNS


def test_remaining_writes_have_successes_and_a_refusal():
    inventory = json.loads(Path(__file__).with_name("port_inventory.json").read_bytes())
    required = {op for op, moved in inventory["ops"].items() if not moved}
    required.update(
        {"delete", "link", "bare", "title", "tags", "untags", "note", "log"}
    )
    successes = defaultdict(set)
    refusals = set()
    for case in OPS:
        assert case.design is None or case.design in DESIGNS
        assert case.op in required
        covered = set()
        for i, (verb, kw) in enumerate(case.calls, 1):
            assert verb in {"put", "link", "delete"}
            if verb == "put":
                op = kw.get("args", {}).get("op")
                kinds = (
                    {op}
                    if op
                    else ({"title", "tags", "untags"} & kw.keys() or {"bare"})
                )
            else:
                kinds = {verb}
            covered.update(kinds)
            if case.refused and i == len(case.calls):
                refusals.update(kinds)
                assert case.op in kinds
            else:
                for kind in kinds:
                    successes[kind].add(case.name)
        assert case.op in covered, case.name
    for op in required:
        if op in LEFT_OUT:
            assert LEFT_OUT[op].strip()
        else:
            assert len(successes[op]) >= (1 if op == "batch_upload_link" else 2), op
            assert op in refusals, op


def test_case_names_are_unique():
    names = [case.name for case in OPS]
    assert len(set(names)) == len(names)


_OUT = os.environ.get("PRECIS_PCB_OPS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_OPS_OUT to an output directory",
)
def test_the_ops_are_recorded(store):
    dump_ops(store, Path(os.environ["PRECIS_PCB_OPS_OUT"]))
