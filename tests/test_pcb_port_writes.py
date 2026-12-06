"""Coverage of the write cases and their opt-in database recorder."""

import os
from pathlib import Path

import pytest

from precis_pcb import design_ops
from tests.port_writes import WRITES, dump_writes


def test_every_inline_operation_has_successes_and_a_refusal():
    operations = set(design_ops.OPS) | {"check"}
    # A valid place queues pcb_place. The database handler always refuses
    # route because the operation is retired.
    queued = {"place"}
    refusal_only = {"route"}
    successes = {op: set() for op in operations}
    refusals = {op: set() for op in operations}
    for case in WRITES:
        if case.refused:
            assert len(case.calls) == 1, case.name
        for call in case.calls:
            op = call["args"]["op"]
            (refusals if case.refused else successes)[op].add(case.name)

    for op in operations - queued - refusal_only:
        assert len(successes[op]) >= 2, op
        assert refusals[op], op
    for op in queued:
        assert not successes[op] and not refusals[op], op
    for op in refusal_only:
        assert not successes[op] and len(refusals[op]) == 1, op


def test_case_names_are_unique():
    names = [case.name for case in WRITES]
    assert len(names) == len(set(names))


_OUT = os.environ.get("PRECIS_PCB_WRITES_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_WRITES_OUT to an output directory",
)
def test_the_writes_are_recorded(store):
    dump_writes(store, Path(os.environ["PRECIS_PCB_WRITES_OUT"]))
