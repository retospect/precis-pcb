"""gr491591 (Reto 2026-10-16, option (a)): the pcb check views are reads.

``get`` ``view='check'``/``'drc'`` compute the run and delta it against
the last RECORDED run, but write no ``pcb_drc_runs``/``pcb_drc_findings``
rows. ``put(args={'op':'check'})`` is the explicit way to record one
(``op='review'`` records too — ``test_pcb_review_job.py``).
"""

from __future__ import annotations

from typing import Any

import pytest

from precis_pcb.handler import PcbHandler

from .test_pcb_declared_pins import _mini_design


def _counts(loaded):
    return len(loaded.checks), sum(len(run["findings"]) for run in loaded.checks)


@pytest.mark.parametrize(
    ("view", "args"),
    [
        ("check", None),
        ("check", {"phase": "netlist"}),
        ("check", {"phase": "fab"}),
        ("drc", None),
    ],
)
def test_get_check_views_write_no_run(
    handler: PcbHandler, make_design, design, view: str, args: dict[str, Any] | None
) -> None:
    make_design("ro-board", _mini_design(), via_put=False)
    before = _counts(design("ro-board"))
    out = handler.get(id="ro-board", view=view, args=args)
    assert _counts(design("ro-board")) == before
    assert "unrecorded run" in out.body
    assert '"op": "check"' in out.body


def test_gerber_drc_banner_writes_no_run(
    handler: PcbHandler, make_design, design
) -> None:
    """``view='gerber'`` asks the same DRC question — also a read."""
    make_design("ro-gerber", _mini_design())
    target, ref = handler._read_target("ro-gerber")
    before = _counts(design("ro-gerber"))
    banner, _n_err = target._gerber_drc_banner(ref.id, "ro-gerber")
    assert _counts(design("ro-gerber")) == before
    assert "unrecorded run" in banner


def test_op_check_records_and_get_compares_against_it(
    handler: PcbHandler, make_design, design
) -> None:
    make_design("ro-rec", _mini_design())
    runs0, rows0 = _counts(design("ro-rec"))

    rec = handler.put(id="ro-rec", args={"op": "check"})
    check = design("ro-rec").checks[-1]
    run_id, findings = check["run"], check["findings"]
    assert run_id is not None
    assert _counts(design("ro-rec")) == (runs0 + 1, rows0 + len(findings))
    assert f"run {run_id[:8]}" in rec.body
    assert "unrecorded run" not in rec.body

    # A later read names the recorded run and still writes nothing —
    # gr496242: the unchanged board is served the run back (reuse), so
    # the head carries its id plus the reused ack, not "unrecorded run".
    before = _counts(design("ro-rec"))
    out = handler.get(id="ro-rec", view="check")
    assert _counts(design("ro-rec")) == before
    assert f"vs run {run_id[:8]}" in out.body
    assert f"reused run {run_id[:8]}" in out.body
    assert "unrecorded run" not in out.body
    assert design("ro-rec").checks[-1]["run"] == run_id


def test_op_check_takes_the_check_args(
    handler: PcbHandler, make_design, design
) -> None:
    """``op='check'`` is ``view='check'`` plus the write: its phase
    argument scopes the recorded run the same way."""
    make_design("ro-phase", _mini_design())
    out = handler.put(id="ro-phase", args={"op": "check", "phase": "netlist"})
    assert "phase netlist (args)" in out.body
    check = design("ro-phase").checks[-1]
    assert check["phase"] == "netlist"
    assert check["run"][:8] in out.body


def test_drc_run_default_is_read_only(handler: PcbHandler, make_design, design) -> None:
    make_design("ro-default", _mini_design())
    target, ref = handler._read_target("ro-default", edit=True)
    before = _counts(design("ro-default"))
    ran = target._drc_run(ref.id, target.store.pcb_load(ref.id))
    assert ran is not None and ran.run_id is None
    assert _counts(target.store.design) == before
    assert _counts(design("ro-default")) == before
    recorded = target._drc_run(ref.id, target.store.pcb_load(ref.id), record=True)
    target.store.commit(target.store.design.revision(), "check")
    assert recorded is not None and recorded.run_id is not None
    assert _counts(design("ro-default"))[0] == before[0] + 1
