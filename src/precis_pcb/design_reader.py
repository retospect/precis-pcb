"""The store's check readers over one design in documents.

Ids belong to this reader: the design and its board are 1, features and
measures are numbered from 1. A measure names no feature by number: see
:meth:`DesignReader.pcb_measures_list`. Only recording a check changes the
design in memory; the caller persists it with ``write_design(...,
expect=...)``.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from precis_pcb import generators, local, route_state, rows
from precis_pcb.design_files import Design, content_hash
from precis_pcb.design_ops import _catalog, _current_routes, _kernel_batch


class DesignReader:
    def __init__(self, design: Design, *, at: str | None = None):
        self.design = design
        self.at = at

    @staticmethod
    def _one(identity: int) -> None:
        if identity != 1:
            raise KeyError(identity)

    def _batch(self) -> dict[str, Any]:
        batch = local._expand_generators(_kernel_batch(self.design, derived=True))
        batch.pop("generators", None)
        return batch

    def pcb_graph(self, ref_id: int) -> dict[str, Any]:
        self._one(ref_id)
        design = self.design
        graph = local.batch_to_graph(
            _kernel_batch(design, derived=True), footprints=_catalog(design)
        )
        board = graph["board"]
        board.update(
            board_id=1, name="main", fold_lines=copy.deepcopy(design.fold_lines or [])
        )
        meta = board["meta"]
        if design.phase is not None:
            meta["phase"] = design.phase
        if design.last_place is not None:
            meta["last_place"] = copy.deepcopy(design.last_place)
        routes = _current_routes(design)
        if routes is not None and routes.get("last_route") is not None:
            meta["last_route"] = copy.deepcopy(routes["last_route"])
        graph["route_status"] = route_state.summarize(self.pcb_route_status(1))
        parts = (design.parts or {}).get("parts") or {}
        for instance in graph["instances"]:
            part = parts.get(instance.get("part_lcsc")) or {}
            instance["part_description"] = copy.deepcopy(part.get("description"))
            instance["extended_part"] = part.get("basic") is False
            if part.get("params"):
                instance["part_params"] = copy.deepcopy(part["params"])
        return graph

    def pcb_features_list(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        out = []
        for number, feature in enumerate(self._batch().get("features") or [], 1):
            geom = copy.deepcopy(feature.get("geom"))
            if feature.get("layers"):
                geom = {**(geom or {}), "layers": list(feature["layers"])}
            if feature.get("reason"):
                geom = {**(geom or {}), "reason": str(feature["reason"])}
            out.append(
                {
                    "feature_id": number,
                    "ftype": str(
                        feature.get("ftype") or feature.get("type") or ""
                    ).strip(),
                    **{k: feature.get(k) for k in ("x", "y", "layer", "fixed", "note")},
                    "rot": rows.rot_deg(feature),
                    "geom": geom,
                }
            )
        return out

    def pcb_measures_list(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        out = []
        for number, measure in enumerate(self._batch().get("measures") or [], 1):
            # Today's spelling, as the kernel on files reads a measure: a
            # row from before a put converted it has ``near`` and bare names.
            measure = rows.measure_row(measure)
            # A feature's number is a database's and none of this reader's
            # (the export writes the point instead). One written by hand
            # names no feature: without a number it resolves to nothing.
            operands = [
                {**operand, "feature_id": None}
                if isinstance(operand, dict) and "feature_id" in operand
                else operand
                for operand in measure.get("operands") or []
            ]
            out.append(
                copy.deepcopy(
                    {
                        "measure_id": number,
                        "metric": str(measure.get("metric") or "").strip(),
                        **{
                            k: measure.get(k)
                            for k in ("direction", "goal", "weight", "reason")
                        },
                        "strength": str(measure.get("strength") or "gauge"),
                        "operands": operands,
                        "meta": dict(measure.get("meta") or {}),
                    }
                )
            )
        return out

    def pcb_generators_for(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        out = {}
        for recipe in self.design.board.get("generators") or []:
            name = recipe["name"]
            stored = (self.design.generated or {}).get(name)
            if stored is None:
                expansion = generators.expand(
                    recipe["generator"], name, recipe.get("params") or {}
                )
                stored = {
                    "version": expansion.version,
                    "refdes": expansion.refdes,
                    "ledger": expansion.ledger,
                }
            out[name] = copy.deepcopy(
                {
                    "generator": recipe["generator"],
                    "params": recipe.get("params") or {},
                    **{key: stored[key] for key in ("version", "refdes", "ledger")},
                }
            )
        return out

    def pcb_local_footprints_for(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        return {
            name: {key: value for key, value in footprint.items() if key != "note"}
            for name, footprint in local._local_footprints(self._batch()).items()
        }

    def pcb_footprints_for(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        return {
            name: {
                key: copy.deepcopy(
                    row.get(key) or [] if key in ("holes", "graphics") else row.get(key)
                )
                for key in (
                    "pads",
                    "pin_map",
                    "courtyard",
                    "centroid",
                    "holes",
                    "graphics",
                )
            }
            for name, row in (
                (self.design.footprints or {}).get("footprints") or {}
            ).items()
        }

    def pcb_netlist_snapshot_latest(self, ref_id: int) -> dict[str, Any] | None:
        self._one(ref_id)
        if not self.design.snapshots:
            return None
        snapshot = self.design.snapshots[-1]
        return copy.deepcopy(
            {
                "snapshot_id": len(self.design.snapshots),
                "content_hash": snapshot["content_hash"],
                "pins": snapshot["pins"],
                "prior": snapshot.get("prior") or [],
                "meta": snapshot.get("meta") or {},
                "created_at": snapshot.get("at"),
            }
        )

    def pcb_planes_list(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        batch = self._batch()
        # The same feature/section precedence as a batch put. Derived
        # rows get their source even in a hand-authored routes document.
        routes = _current_routes(self.design)
        batch["planes"] = [
            {**p, "source": "authored"} for p in self.design.board.get("planes") or []
        ] + [{**p, "source": "derived"} for p in (routes or {}).get("planes") or []]
        return sorted(
            local._plane_rows(batch, self.pcb_features_list(1)),
            key=lambda p: (p["layer"], p["net"]),
        )

    def pcb_fixed_copper_list(self, board_id: int) -> list[dict[str, Any]]:
        self._one(board_id)
        return copy.deepcopy(self.design.fixed_copper)

    def pcb_copper_list(self, board_id: int) -> list[dict[str, Any]]:
        self._one(board_id)
        routes = _current_routes(self.design)
        return copy.deepcopy(
            (routes or {}).get("copper") or []
        ) + self.pcb_fixed_copper_list(1)

    def pcb_route_status(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        batch = self._batch()
        graph = local.batch_to_graph(batch, footprints=_catalog(self.design))
        routes = (_current_routes(self.design) or {}).get("routes") or {}
        return [
            {
                "name": n["name"],
                "net_class": n["net_class"],
                "domain": n["domain"],
                "status": (routes.get(n["name"]) or {}).get("status") or "unrouted",
                "note": (routes.get(n["name"]) or {}).get("note"),
            }
            for n in graph["nets"]
        ]

    def pcb_board_ref_id(self, board_id: int) -> int:
        self._one(board_id)
        return 1

    def pcb_drc_previous_run(
        self, board_id: int, *, phase: str | None = None
    ) -> tuple[str | None, list[dict[str, Any]]]:
        self._one(board_id)
        checks = self.design.checks
        if phase is not None and any(c.get("phase") is not None for c in checks):
            checks = [c for c in checks if c.get("phase") == phase]
        if not checks:
            return None, []
        check = checks[-1]
        return check["run"], copy.deepcopy(check["findings"])

    def pcb_drc_run_freshness(
        self, ref_id: int, run_id: str | None
    ) -> dict[str, Any] | None:
        self._one(ref_id)
        if run_id is None:
            return None
        check = next(
            (c for c in reversed(self.design.checks) if c["run"] == run_id), {}
        )
        routes = self.design.routes_document()
        routed = None if routes is None else content_hash(routes)
        return {
            "stale": check.get("for") != self.design.revision()
            or check.get("routes") != routed,
            "recorded_revision": check.get("for"),
            "current_revision": self.design.revision(),
            "recorded_at": check.get("at"),
            "pads_only": check.get("pads_only"),
            "scope": check.get("scope") or "full",
        }

    def pcb_write_drc_findings(
        self,
        board_id: int,
        run_id: str,
        findings: list[dict[str, Any]],
        *,
        pads_only: bool = False,
        phase: str | None = None,
        scope: str = "full",
    ) -> None:
        self._one(board_id)
        routes = self.design.routes_document()
        at = (
            self.at
            if self.at is not None
            else datetime.now(UTC).isoformat(timespec="seconds")
        )
        previous: dict[str, list[str]] = {}
        for check in self.design.checks:
            for finding in check["findings"]:
                key = finding.get("finding_key")
                seen = finding.get("first_seen_at") or check.get("at")
                if key is not None and seen is not None:
                    previous.setdefault(key, []).append(seen)
        recorded = []
        for finding in findings:
            key = finding.get("finding_key")
            recorded.append(
                {
                    "rule": finding["rule"],
                    "severity": finding["severity"],
                    "objects": copy.deepcopy(finding.get("objects") or []),
                    "detail": finding.get("detail"),
                    "waived_by": None,
                    "finding_key": key,
                    "margin_mm": finding.get("margin_mm"),
                    "location": finding.get("location"),
                    "first_seen_at": min(previous[key], key=datetime.fromisoformat)
                    if key in previous
                    else at,
                }
            )
        self.design.checks.append(
            {
                "for": self.design.revision(),
                "routes": None if routes is None else content_hash(routes),
                "run": run_id,
                "phase": phase,
                "scope": scope,
                "pads_only": pads_only,
                "at": at,
                "findings": recorded,
            }
        )

    def get_ref(self, *, kind: str, id: int | str) -> SimpleNamespace | None:
        if isinstance(id, int):
            self._one(id)
        if kind != "pcb" or id not in (1, self.design.slug):
            return None
        meta = copy.deepcopy(self.design.board.get("meta") or {})
        if self.design.last_place is not None:
            meta["last_place"] = copy.deepcopy(self.design.last_place)
        if (self.design.routes or {}).get("last_route") is not None:
            meta["last_route"] = copy.deepcopy(self.design.routes["last_route"])
        return SimpleNamespace(
            id=1,
            slug=self.design.slug,
            title=self.design.title,
            meta=meta,
        )

    def recent_refs(
        self, kinds: list[str], *, parent_id: int | None = None, limit: int = 30
    ) -> list[Any]:
        if parent_id is not None:
            self._one(parent_id)
        return []
