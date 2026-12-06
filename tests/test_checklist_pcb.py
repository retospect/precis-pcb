"""checklist kind, slice 2+3 (docs/backlog/checklist-kind.md): the pcb
pre-tapeout instance, the pcb bridge (fingerprints + tool checkers),
kind-default assignments, argument-thread rendering, and the
``checklist_clean`` evaluator — all on the real test DB.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from precis.checklist import compute_statuses
from precis.dispatch import Hub
from precis.errors import BadInput, NotFound
from precis.handlers.checklist import ChecklistHandler
from precis.jobs.checklist_sync import (
    check_drift,
    load_checklist_file,
    sync_all,
)
from precis.store import Store
from precis.workers.auto_check_evaluators import (
    REGISTRY,
    checklist_clean,
    validate_auto_check_spec,
)
from precis_pcb.checklist_bridge import TOOL_CHECKERS, PcbBridge
from precis_pcb.checklists import checklists_dir

_TAPEOUT = checklists_dir() / "pcb-tapeout.yaml"


def _handler(store: Store) -> ChecklistHandler:
    return ChecklistHandler(hub=Hub(store=store))


def _board(seed_board, slug: str = "cl-board") -> int:
    """A two-part board: U1 (3 pins) and R1 (2 pins), nets VCC/GND/SIG;
    U1.3 is left unconnected on purpose (a netlist exception)."""
    return seed_board(
        slug,
        dict(
            components=[
                {
                    "refdes": "U1",
                    "label": "MCU",
                    "pins": [{"name": "1"}, {"name": "2"}, {"name": "3"}],
                },
                {"refdes": "R1", "label": "R", "pins": [{"name": "1"}, {"name": "2"}]},
            ],
            nets=[{"name": "VCC"}, {"name": "GND"}, {"name": "SIG"}],
            connections=[
                {"net": "VCC", "refdes": "U1", "pin": "1"},
                {"net": "VCC", "refdes": "R1", "pin": "1"},
                {"net": "GND", "refdes": "U1", "pin": "2"},
                {"net": "GND", "refdes": "R1", "pin": "2"},
            ],
        ),
    )


def _local_checklist(store: Store, name: str = "cl", **extra: Any) -> ChecklistHandler:
    h = _handler(store)
    h.put(
        id=name,
        items=[
            {
                "name": "judge-me",
                "phase": "schematic",
                "severity": "blocking",
                "prevents": "a judgment failure ships",
            },
            {
                "name": "drc-clean",
                "phase": "layout",
                "severity": "blocking",
                "decidability": "tool",
                "prevents": "a DRC error ships",
            },
            {
                "name": "advice",
                "phase": "fab",
                "severity": "advisory",
                "prevents": "an advisory failure ships",
            },
        ],
        **extra,
    )
    return h


# ── shipped content ─────────────────────────────────────────────────────


class TestShippedTapeout:
    def test_yaml_loads_with_phases_and_mandatory_prevents(self) -> None:
        cf = load_checklist_file(_TAPEOUT)
        assert cf.name == "pcb-tapeout"
        assert cf.default_for == ("pcb",)
        assert len(cf.items) >= 40
        phases = []
        for it in cf.items:
            assert str(it.get("prevents") or "").strip(), it["name"]
            assert it["severity"] in ("blocking", "advisory")
            if it["phase"] not in phases:
                phases.append(it["phase"])
        assert phases == ["schematic", "netlist", "layout", "fab"]

    def test_every_tool_item_has_a_checker_and_vice_versa(self) -> None:
        cf = load_checklist_file(_TAPEOUT)
        tool_items = {it["name"] for it in cf.items if it.get("decidability") == "tool"}
        assert tool_items == set(TOOL_CHECKERS)

    def test_item_names_unique(self) -> None:
        cf = load_checklist_file(_TAPEOUT)
        names = [it["name"] for it in cf.items]
        assert len(names) == len(set(names))

    @pytest.mark.db_only(reason="core checklist sync locks and reads app_state by SQL")
    def test_bundled_sync_lands_pcb_tapeout_as_pcb_default(self, store: Store) -> None:
        out = sync_all(store, src_dir=checklists_dir())
        assert out["status"] == "ok"
        cl = store.checklist_get("pcb-tapeout")
        assert cl is not None
        assert cl["origin"] == "shipped"
        assert cl["default_for"] == ["pcb"]
        items = store.checklist_items_current(cl["id"])
        assert [it["phase"] for it in items][:1] == ["schematic"]
        assert items[-1]["phase"] == "fab"
        assert all(it["origin"] == "shipped" for it in items)
        assert check_drift(store, src_dir=checklists_dir()) == []

    @pytest.mark.db_only(reason="core checklist sync locks and reads app_state by SQL")
    def test_sync_default_for_change_is_applied_and_drift_seen(
        self, tmp_path: Path, store: Store
    ) -> None:
        yaml_path = tmp_path / "cl.yaml"
        yaml_path.write_text(
            "name: dflt\nitems:\n  - name: a\n    prevents: x\n", encoding="utf-8"
        )
        sync_all(store, src_dir=tmp_path)
        cl = store.checklist_get("dflt")
        assert cl is not None and cl["default_for"] == []
        yaml_path.write_text(
            "name: dflt\ndefault_for: [pcb]\nitems:\n  - name: a\n    prevents: x\n",
            encoding="utf-8",
        )
        assert check_drift(store, src_dir=tmp_path) == [
            {
                "checklist": "dflt",
                "item": None,
                "reason": "default_for differs from the shipped file",
            }
        ]
        sync_all(store, src_dir=tmp_path)
        cl = store.checklist_get("dflt")
        assert cl is not None and cl["default_for"] == ["pcb"]
        assert check_drift(store, src_dir=tmp_path) == []


# ── pcb bridge: fingerprints ─────────────────────────────────────────────


# ── pcb bridge: tool checkers ────────────────────────────────────────────


class TestPcbToolCheckers:
    def test_netlist_exceptions_lists_unconnected_and_dangling(
        self, seed_board, host, records
    ) -> None:
        ref_id = _board(seed_board)
        res = PcbBridge(host=host).tool_check(
            records, ref_id, "netlist-exceptions-clean"
        )
        assert res is not None and res.verdict == "fail"
        assert res.evidence["unconnected_pins"] == ["U1.3"]
        assert res.evidence["dangling_nets"] == ["SIG"]


# ── handler on a pcb target ──────────────────────────────────────────────


@pytest.mark.usefixtures("host_hooks")
class TestHandlerOnPcb:
    def test_verdict_computes_fingerprint_and_stores_anchors(
        self, seed_board, host, records
    ) -> None:
        ref_id = _board(seed_board)
        h = _local_checklist(records)
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        resp = h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="judge-me",
            verdict="pass",
            anchors=["U1"],
        )
        assert "fingerprint over U1" in resp.body
        cl = records.checklist_get("cl")
        assert cl is not None
        v = records.checklist_verdict_latest(
            target_ref_id=ref_id, checklist_id=cl["id"], item_name="judge-me"
        )
        assert v is not None
        assert v["anchors"] == ["U1"]
        assert (
            v["fingerprint"]
            == PcbBridge(host=host).fingerprint(records, ref_id, ["U1"]).digest
        )

    def test_unknown_anchor_rejected(self, seed_board, records) -> None:
        _board(seed_board)
        h = _local_checklist(records)
        with pytest.raises(NotFound, match="U99"):
            h.edit(
                id="cl",
                op="verdict",
                target="pcb:cl-board",
                item="judge-me",
                verdict="pass",
                anchors=["U99"],
            )

    def test_status_goes_stale_when_anchored_scope_changes(
        self, seed_board, handler, records
    ) -> None:
        _board(seed_board)
        h = _local_checklist(records)
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="judge-me",
            verdict="pass",
            anchors=["SIG"],
        )
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "stale" not in body
        # unrelated edit: SIG untouched
        handler.put(
            id="cl-board",
            args=dict(
                components=[{"refdes": "C1", "pins": [{"name": "1"}]}],
                nets=[],
                connections=[{"net": "VCC", "refdes": "C1", "pin": "1"}],
            ),
        )
        assert "stale" not in h.get(id="cl", target="pcb:cl-board").body
        # SIG gains a member: the anchored verdict is stale
        handler.put(
            id="cl-board",
            args=dict(
                components=[],
                nets=[],
                connections=[{"net": "SIG", "refdes": "U1", "pin": "3"}],
            ),
        )
        assert "stale (target changed)" in h.get(id="cl", target="pcb:cl-board").body

    def test_tool_item_reads_live_checker_and_waiver_overrides(
        self, seed_board, job_reader, records
    ) -> None:
        ref_id = _board(seed_board)
        h = _local_checklist(records)
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "not run (no DRC run" in body
        assert "INCOMPLETE" in body
        job_reader(ref_id).pcb_write_drc_findings(
            ref_id,
            "run-9",
            [{"rule": "clearance", "severity": "error", "objects": [], "detail": ""}],
        )
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "run run-9" in body and "BLOCKED" in body
        with pytest.raises(BadInput, match="rationale"):
            h.edit(
                id="cl",
                op="verdict",
                target="pcb:cl-board",
                item="drc-clean",
                verdict="waived",
            )
        h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="drc-clean",
            verdict="waived",
            evidence={"rationale": "clearance finding is on a test pad we accept"},
        )
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "waived" in body and "BLOCKED" not in body

    def test_kind_default_assignment_counts_as_assigned(
        self, seed_board, records
    ) -> None:
        _board(seed_board)
        h = _local_checklist(records, default_for=["pcb"])
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "kind default for pcb" in body
        assert "no checklist assigned" not in body
        with pytest.raises(BadInput, match="kind default"):
            h.edit(id="cl", op="unassign", target="pcb:cl-board")
        listing = h.get(target="pcb:cl-board").body
        assert "cl" in listing and "kind default" in listing

    def test_get_target_without_id_lists_applicable(self, seed_board, records) -> None:
        _board(seed_board)
        h = _local_checklist(records)
        # Exercise the empty assignment list before assigning the local checklist.
        shipped = records.checklist_get("pcb-tapeout")
        records.checklist_set_default_for(checklist_id=shipped["id"], default_for=[])
        assert "no checklist assigned" in h.get(target="pcb:cl-board").body
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        body = h.get(target="pcb:cl-board").body
        assert "explicit" in body

    def test_threads_render_open_questions_and_dangling_anchors(
        self, seed_board, records
    ) -> None:
        _board(seed_board)
        h = _local_checklist(records)
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        h.edit(
            id="cl",
            op="add_note",
            target="pcb:cl-board",
            item="judge-me",
            name="q1",
            note_kind="question",
            body="does U1 need a pull-up on pin 3?",
            about=["U1", "U42"],
        )
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "1 open question(s)" in body
        assert "OPEN" in body and "dangling: U42" in body
        h.edit(
            id="cl",
            op="add_note",
            target="pcb:cl-board",
            item="judge-me",
            name="d1",
            note_kind="decision",
            body="yes — 10k to VCC",
            re="q1",
        )
        body = h.get(id="cl", target="pcb:cl-board").body
        assert "0 open question(s)" in body


# ── status engine directly ───────────────────────────────────────────────


@pytest.mark.usefixtures("host_hooks")
def test_compute_statuses_three_values_on_pcb(seed_board, records) -> None:
    ref_id = _board(seed_board)
    h = _local_checklist(records)
    cl = records.checklist_get("cl")
    assert cl is not None
    h.edit(id="cl", op="assign", target="pcb:cl-board")
    h.edit(id="cl", op="verdict", target="pcb:cl-board", item="advice", verdict="n/a")
    items = records.checklist_items_current(cl["id"], target_ref_id=ref_id)
    verdicts = records.checklist_verdicts_latest_for_target(
        target_ref_id=ref_id, checklist_id=cl["id"]
    )
    by_name = {
        st.name: st
        for st in compute_statuses(
            records, items=items, verdicts=verdicts, kind="pcb", ref_id=ref_id
        )
    }
    assert by_name["judge-me"].status == "not checked"
    assert by_name["drc-clean"].status.startswith("not run")
    assert by_name["drc-clean"].source == "tool"
    assert by_name["advice"].status == "n/a" and by_name["advice"].settled


# ── checklist_clean evaluator ────────────────────────────────────────────


@pytest.mark.usefixtures("host_hooks")
class TestChecklistCleanEvaluator:
    def test_registered_with_validator(self) -> None:
        assert REGISTRY["checklist_clean"] is checklist_clean.evaluate
        with pytest.raises(BadInput):
            validate_auto_check_spec({"type": "checklist_clean", "checklist": "x"})
        validate_auto_check_spec(
            {"type": "checklist_clean", "checklist": "x", "target": "pcb:y"}
        )

    def test_none_until_assigned_and_settled_false_on_fail_true_when_clean(
        self, seed_board, job_reader, records
    ) -> None:
        ref_id = _board(seed_board)
        h = _local_checklist(records)
        spec = {"type": "checklist_clean", "checklist": "cl", "target": "pcb:cl-board"}
        assert checklist_clean.evaluate(records, spec) is None  # not assigned
        h.edit(id="cl", op="assign", target="pcb:cl-board")
        assert checklist_clean.evaluate(records, spec) is None  # nothing checked
        h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="judge-me",
            verdict="fail",
        )
        assert checklist_clean.evaluate(records, spec) is False
        h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="judge-me",
            verdict="pass",
        )
        assert checklist_clean.evaluate(records, spec) is None  # drc not run
        job_reader(ref_id).pcb_write_drc_findings(
            ref_id,
            "run-1",
            [{"rule": "silk", "severity": "warn", "objects": [], "detail": ""}],
        )
        # advisory item still unchecked — never blocks
        assert checklist_clean.evaluate(records, spec) is True
        # a later "not checkable" on the blocking item re-opens the gate
        h.edit(
            id="cl",
            op="verdict",
            target="pcb:cl-board",
            item="judge-me",
            verdict="not checkable",
            evidence={"reason": "no datasheet facts for U1"},
        )
        assert checklist_clean.evaluate(records, spec) is None

    def test_unknown_checklist_is_spec_error(self, records) -> None:
        with pytest.raises(BadInput, match="not found"):
            checklist_clean.evaluate(
                records, {"checklist": "nope", "target": "pcb:whatever"}
            )
