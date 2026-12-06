"""Coverage of the authoring cases and their opt-in database recorder."""

import os
from pathlib import Path

import pytest

from precis.batch_door import BATCH_KEYS
from tests.port_puts import PUTS, dump_puts


def test_authoring_coverage():
    words = {word for case in PUTS for word in case.covers}
    assert (
        BATCH_KEYS
        | {
            "new",
            "small",
            "realistic",
            "catalog",
            "pins",
            "outline",
            "planes",
            "stackup",
            "again",
            "second",
            "copper",
            "routed",
            "pose",
            "title",
            "tags",
            "untags",
            "regenerate",
            "script",
            "run",
            "batch_ref",
            "autoplace",
            "jobs",
            "datasheets",
            "refused",
            "missing-pin",
            "duplicate-refdes",
            "one-end",
            "unknown-part",
            "unknown-key",
            "blank-slug",
            "existing",
            "rollback",
            "fanout",
            "measure-bound",
            "stackup-preset",
            "phase",
            "check",
        }
        <= words
    )
    used = {
        key
        for case in PUTS
        for call in (case.calls[:-1] if case.refused else case.calls)
        for key in call.get("args", {})
    }
    assert used >= BATCH_KEYS | {"planes"}
    edits = {
        "add-part",
        "remove-part",
        "rename-part",
        "part-number",
        "change-net",
        "remove-net",
        "title",
    }
    second = [case for case in PUTS if "second" in case.covers]
    assert all(
        len(case.calls) == 2 and len(edits.intersection(case.covers)) == 1
        for case in second
    )
    assert edits == {
        edit for case in second for edit in edits.intersection(case.covers)
    }
    assert sum("copper" in case.covers for case in second) >= 2
    for case in second:
        batch = case.calls[0]["args"]
        # The EWOD generator emits ARR1 at its placed seed.
        assert batch.get("generators") or any(
            c.get("x") is not None and c.get("y") is not None
            for c in batch["components"]
        ), case.name
    assert sum(case.refused for case in PUTS) >= 12
    assert all(case.refused == ("refused" in case.covers) for case in PUTS)


def test_case_names_are_unique():
    names = [case.name for case in PUTS]
    assert len(names) == len(set(names))


_OUT = os.environ.get("PRECIS_PCB_PUTS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_PUTS_OUT to an output directory",
)
def test_the_puts_are_recorded(store):
    dump_puts(store, Path(os.environ["PRECIS_PCB_PUTS_OUT"]))
