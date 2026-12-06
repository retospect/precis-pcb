"""gr492096 (Reto 2026-10-16, option (2)): a recorded DRC run goes stale
when the board changes after it.

Every recorded run (``op='check'``/``op='review'``) stores the design
revision it checked. The four readers of the latest run — the
``netlist_drc_clean`` gate, the checklist drc-clean item, argue, and the
quest board — call a run whose revision differs from the board's current
one "stale, re-check", and a stale run never counts as clean.
"""

from __future__ import annotations

from datetime import UTC, datetime

from precis_pcb.argue import vitals
from precis_pcb.auto_check import netlist_drc_clean
from precis_pcb.checklist_bridge import _check_drc
from precis_pcb.design_jobs import JobEdit
from precis_pcb.handler import PcbHandler
from precis_pcb.web.quest_board import _drc_section
from tests.host_fixtures import edit_design

from .test_pcb_declared_pins import _mini_design


def _readers(handler, slug):
    host, records = handler.host, handler.hub.store
    number = host.documents().thing(slug)
    reader = JobEdit.for_number(host, records, number)
    return {
        "gate": netlist_drc_clean.for_host(host)(records, {"pcb": slug}),
        "checklist": _check_drc(reader, number),
        "argue": vitals(reader, number)["drc"],
        "quest": _drc_section(reader, number),
    }


def _recorded(handler, slug):
    handler.put(id=slug, args=_mini_design())
    handler.put(id=slug, args={"op": "check"})
    return slug


def test_recorded_run_with_no_edit_is_current(handler: PcbHandler, design) -> None:
    slug = _recorded(handler, "st-same")
    check = design(slug).checks[-1]
    assert check["for"] == design(slug).revision()
    # A get view in between writes nothing and changes nothing.
    handler.get(id="st-same", view="check")
    r = _readers(handler, slug)
    # _mini_design carries real errors: the verdict is a fail, not "unknown".
    assert r["gate"] is False
    assert r["checklist"].verdict == "fail"
    assert isinstance(r["argue"], dict) and r["argue"]
    assert r["quest"]["has_run"] and not r["quest"]["stale"]


def test_edit_after_check_makes_all_four_readers_stale(handler: PcbHandler) -> None:
    slug = _recorded(handler, "st-edit")
    handler.put(id="st-edit", args={"op": "move", "refdes": "U1", "x": 7.0, "y": 3.0})
    r = _readers(handler, slug)
    assert r["gate"] is None
    assert r["checklist"].verdict is None
    assert "stale, re-check" in (r["checklist"].reason or "")
    assert r["argue"] == "stale, re-check"
    assert r["quest"]["stale"] is True
    # Re-recording clears it.
    handler.put(id="st-edit", args={"op": "check"})
    assert _readers(handler, slug)["quest"]["stale"] is False


def test_run_without_a_revision_stamp_is_stale(handler: PcbHandler, design) -> None:
    """A run recorded before revision stamping cannot be shown current."""
    slug = _recorded(handler, "st-legacy")
    check = design(slug).checks[-1]
    run_id = check["run"]
    with edit_design(handler.host, slug) as saved:
        saved.checks[-1]["for"] = None
    target, ref = handler._read_target(slug)
    assert target.store.pcb_drc_run_stale(ref.id, run_id)
    assert (
        netlist_drc_clean.for_host(handler.host)(handler.hub.store, {"pcb": slug})
        is None
    )


def test_recording_does_not_change_the_revision(handler: PcbHandler, design) -> None:
    slug = _recorded(handler, "st-rev")
    rev = design(slug).revision()
    handler.put(id="st-rev", args={"op": "check", "phase": "netlist"})
    assert design(slug).revision() == rev


def test_get_views_leave_the_board_meta_untouched(handler: PcbHandler, design) -> None:
    slug = _recorded(handler, "st-meta")
    before = design(slug)
    assert before.checks[-1]["for"]
    for view in ("check", "drc"):
        handler.get(id="st-meta", view=view)
    assert design(slug).stored == before.stored


def test_phase_claim_changes_the_revision_but_a_cart_record_does_not(
    handler: PcbHandler, design
) -> None:
    """``op='phase'`` re-tiers severities, so it stales the run; the
    ``jlc_order`` cart record ``op='order'`` writes changes no verdict."""
    slug = _recorded(handler, "st-keys")
    rev = design(slug).revision()
    with edit_design(handler.host, slug) as saved:
        saved.order = {"jlc_order": {"cart": "x"}}
    assert design(slug).revision() == rev
    handler.put(id="st-keys", args={"op": "phase", "phase": "fab"})
    assert design(slug).revision() != rev


def test_check_view_flags_a_stale_baseline_and_a_fresh_run_clears_it(
    handler: PcbHandler, design
) -> None:
    slug = _recorded(handler, "st-view")
    check = design(slug).checks[-1]
    run_id = check["run"]
    assert "stale baseline" not in handler.get(id="st-view", view="check").body
    handler.put(id="st-view", args={"op": "move", "refdes": "U1", "x": 7.0, "y": 3.0})
    body = handler.get(id="st-view", view="check").body
    assert f"vs run {run_id[:8]}" in body
    current_revision = design(slug).revision()
    assert check["for"] != current_revision
    recorded_at = datetime.fromisoformat(check["at"]).astimezone(UTC)
    assert (
        f"stale baseline: that run was recorded "
        f"{recorded_at:%Y-%m-%d %H:%MZ} at revision "
        f"{check['for'][:8]}; the board is now at revision "
        f"{current_revision[:8]}"
    ) in body
    assert "stale baseline" in handler.get(id="st-view", view="drc").body
    # Recording names the stale baseline once; the next read is current.
    assert "stale baseline" in handler.put(id="st-view", args={"op": "check"}).body
    assert "stale baseline" not in handler.get(id="st-view", view="check").body


def test_op_check_with_no_edit_keeps_its_baseline_current(handler: PcbHandler) -> None:
    """Recording prunes the superseded run's stamp; freshness is taken
    before the write, so an unchanged board never reads as stale."""
    _recorded(handler, "st-twice")
    assert "stale baseline" not in handler.put(id="st-twice", args={"op": "check"}).body
