"""The kind hooks of ``pcb``: what precis asks the handler for by name.

Before the split precis imported the pcb modules directly at these points.
Now it asks the ``pcb`` handler for an optional method through
``precis.dispatch.kind_hook`` / ``precis.dispatch.iter_kind_hooks`` (the list
and the call shapes are in ``precis.protocol.KindHooks`` in precis-mcp), and
treats a missing method as "this server does not serve that kind". Each
method below is the code that was cut from precis-mcp, behind the hook's
signature.

:class:`PcbKindHooks` is a base class of ``PcbHandler``. Every method is a
``staticmethod``: precis may call a hook on the class, with no ``Hub``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from precis_pcb.host import require_host


class PcbKindHooks:
    """Base of ``PcbHandler``: the optional methods precis asks for."""

    @staticmethod
    def checklist_bridge(*, host=None) -> Any:
        """``precis.checklist.status.bridge_for('pcb')``."""
        require_host(host)
        from precis_pcb.checklist_bridge import PcbBridge

        return PcbBridge(host=host)

    @staticmethod
    def checklist_default_applies(
        store: Any, checklist: dict[str, Any], ref_id: int, *, host=None
    ) -> bool:
        """``precis.checklist.status.default_applies`` for kind ``pcb``: the
        conditional ``pcb-mech-env`` default (the core has already checked that
        the checklist lists ``pcb`` under ``default_for``)."""
        require_host(host)
        if checklist["name"] != "pcb-mech-env":
            return True
        from precis_pcb.checklist_bridge import mech_env_applies
        from precis_pcb.design_hooks import hook_store

        store = hook_store(store, host, ref_id)
        graph = store.pcb_graph(ref_id)
        if mech_env_applies(graph):
            return True
        return mech_env_applies({**graph, "features": store.pcb_features_list(ref_id)})

    @staticmethod
    def drc_clean_verdict(
        store: Any, ref_id: int, *, board: str, host=None
    ) -> tuple[bool, str]:
        """The ``drc-clean`` plan gate (``precis.plans.gates._drc_clean``):
        ``(open, why)``. ``board`` is the design's handle for the message."""
        require_host(host)
        from precis_pcb.design_hooks import hook_store

        store = hook_store(store, host, ref_id)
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
    def quest_board_panel(
        store: Any, live_servers: list[Any], *, host=None
    ) -> dict[str, Any] | None:
        """The board panel of a quest page (``precis_web.routes.refs``)."""
        require_host(host)
        from precis_pcb.web.quest_board import board_panel

        return board_panel(store, live_servers, host=host)

    @staticmethod
    def quest_board_declares_objectives(
        quest_meta: dict[str, Any] | None, *, host=None
    ) -> bool:
        require_host(host)
        from precis_pcb.web.quest_board import declares_objectives

        return declares_objectives(quest_meta)

    @staticmethod
    def import_sandbox_run(
        store: Any, out_dir: Path, *, run_job: int, host=None
    ) -> Any:
        """Import the design a harvested sandbox run produced (its manifest
        says ``kind: pcb``): ``precis.workers.executors._sandbox_harvest``.
        Returns a Response (the harvest appends ``.body`` to its messages);
        raises ``PrecisError`` to refuse."""
        require_host(host)
        from precis_pcb.ingest.pcb_workspace import import_pcb_run

        return import_pcb_run(store, out_dir, run_job=run_job, host=host)

    @staticmethod
    def auto_check_evaluators(*, host=None) -> dict[str, Callable[..., bool | None]]:
        """The ``meta.auto_check`` evaluators this kind contributes
        (``precis.workers.auto_check_evaluators.evaluators``)."""
        require_host(host)
        from precis_pcb.auto_check import (
            netlist_drc_clean,
            placement_legal,
            route_complete,
        )

        return {
            name: module.for_host(host)
            for name, module in (
                ("placement_legal", placement_legal),
                ("route_complete", route_complete),
                ("netlist_drc_clean", netlist_drc_clean),
            )
        }
