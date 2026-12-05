"""Reference implementations of the kind hooks precis-mcp's core now calls.

Cut out of precis-mcp when the pcb kind left (source commit in
``SPLIT-NOTES.md``). Before the split the core imported the pcb modules
directly at these points; now it asks the ``pcb`` handler for an optional
method through ``precis.dispatch.kind_hook`` /
``precis.dispatch.iter_kind_hooks`` (the list and the call shapes are in
``precis.protocol.KindHooks`` in precis-mcp). Each method below is the code
that was removed from the core, behind the hook's signature.

NOT WIRED, NOT TESTED. Intended use: mix :class:`PcbKindHooks` into
``PcbHandler`` (every method is a ``staticmethod``: the core calls them with
no ``Hub``) and fix the imports to the package's final layout. Import paths
here are those of the source commit (``precis.checklist.pcb``,
``precis_web.quest_board``, ...), i.e. as the files sit in this repository
today.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any


class PcbKindHooks:
    """Mixin for ``PcbHandler``: the optional methods the core asks for."""

    @staticmethod
    def checklist_bridge() -> Any:
        """``precis.checklist.status.bridge_for('pcb')``."""
        from precis.checklist.pcb import PcbBridge

        return PcbBridge()

    @staticmethod
    def checklist_default_applies(
        store: Any, checklist: dict[str, Any], ref_id: int
    ) -> bool:
        """``precis.checklist.status.default_applies`` for kind ``pcb``: the
        conditional ``pcb-mech-env`` default (the core has already checked that
        the checklist lists ``pcb`` under ``default_for``)."""
        if checklist["name"] != "pcb-mech-env":
            return True
        from precis.checklist.pcb import mech_env_applies

        graph = store.pcb_graph(ref_id)
        if mech_env_applies(graph):
            return True
        return mech_env_applies({**graph, "features": store.pcb_features_list(ref_id)})

    @staticmethod
    def drc_clean_verdict(store: Any, ref_id: int, *, board: str) -> tuple[bool, str]:
        """The ``drc-clean`` plan gate (``precis.plans.gates._drc_clean``):
        ``(open, why)``. ``board`` is the design's handle for the message."""
        run_id, findings = store.pcb_drc_findings_latest(ref_id)
        if run_id is None:
            return False, f"no DRC run yet on {board}"
        run = str(run_id)[:12]
        if store.pcb_drc_run_stale(ref_id, run_id):
            return False, f"{board} changed since DRC run {run}; the check must re-run"
        errors = [
            f
            for f in findings
            if f.get("severity") == "error" and not f.get("waived_by")
        ]
        if errors:
            return False, f"{len(errors)} DRC error(s) on {board} (run {run})"
        warns = sum(1 for f in findings if f.get("severity") != "error")
        return True, f"DRC clean on {board} (run {run}, {warns} warning(s))"

    @staticmethod
    def quest_board_panel(store: Any, live_servers: list[Any]) -> dict[str, Any] | None:
        """The board panel of a quest page (``precis_web.routes.refs``)."""
        from precis_web.quest_board import board_panel

        return board_panel(store, live_servers)

    @staticmethod
    def quest_board_declares_objectives(quest_meta: dict[str, Any] | None) -> bool:
        from precis_web.quest_board import declares_objectives

        return declares_objectives(quest_meta)

    @staticmethod
    def import_sandbox_run(store: Any, out_dir: Path, *, run_job: int) -> Any:
        """Import the design a harvested sandbox run produced (its manifest
        says ``kind: pcb``): ``precis.workers.executors._sandbox_harvest``.
        Returns a Response (the harvest appends ``.body`` to its messages);
        raises ``PrecisError`` to refuse."""
        from precis.ingest.pcb_workspace import import_pcb_run

        return import_pcb_run(store, out_dir, run_job=run_job)

    @staticmethod
    def auto_check_evaluators() -> dict[str, Callable[..., bool | None]]:
        """The ``meta.auto_check`` evaluators this kind contributes
        (``precis.workers.auto_check_evaluators.evaluators``)."""
        from precis.workers.auto_check_evaluators import (
            netlist_drc_clean,
            placement_legal,
            route_complete,
        )

        return {
            "placement_legal": placement_legal.evaluate,
            "route_complete": route_complete.evaluate,
            "netlist_drc_clean": netlist_drc_clean.evaluate,
        }
