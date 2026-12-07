"""Store-shaped reads over one loaded design.

DesignReader runs offline checks with reader-local identities and catalogue
snapshots. ViewReader joins the design to its host's catalogue and records
for one handler call. EditReader applies handler writes to the loaded design.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from dataclasses import fields
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from mcp_dispatch_store import canonical_json

from precis_pcb import catalog as pcb_catalog
from precis_pcb import design_ops, generators, geom, local, route_state, rows
from precis_pcb.capabilities import validate_class_voltage
from precis_pcb.design_files import (
    DESIGN,
    LOG,
    POSE_KEYS,
    Design,
    content_hash,
    list_designs,
    load_design,
    require_current_documents,
    write_design,
)
from precis_pcb.design_ops import _catalog, _current_routes, _kernel_batch
from precis_pcb.host import Catalog, Designs


class DesignReader:
    def __init__(self, design: Design, *, at: str | None = None):
        self.design = design
        self.at = at

    ref_id = 1

    def _one(self, identity: int) -> None:
        if identity != self.ref_id:
            raise KeyError(identity)

    def _batch(self) -> dict[str, Any]:
        batch = local._expand_generators(_kernel_batch(self.design, derived=True))
        batch.pop("generators", None)
        return batch

    def _graph_footprints(self) -> dict[str, dict[str, Any]]:
        return _catalog(self.design)

    def _part(self, number: str | None) -> Mapping[str, Any]:
        return ((self.design.parts or {}).get("parts") or {}).get(number) or {}

    def pcb_graph(self, ref_id: int) -> dict[str, Any]:
        self._one(ref_id)
        design = self.design
        graph = local.batch_to_graph(
            _kernel_batch(design, derived=True), footprints=self._graph_footprints()
        )
        board = graph["board"]
        board.update(
            board_id=self.ref_id,
            name="main",
            fold_lines=copy.deepcopy(design.fold_lines or []),
        )
        meta = board["meta"]
        if design.order is not None:
            meta.update(copy.deepcopy(design.order))
        if design.phase is not None:
            meta["phase"] = design.phase
        if design.last_place is not None:
            meta["last_place"] = copy.deepcopy(design.last_place)
        routes = _current_routes(design)
        if routes is not None and routes.get("last_route") is not None:
            meta["last_route"] = copy.deepcopy(routes["last_route"])
        graph["route_status"] = route_state.summarize(self.pcb_route_status(ref_id))
        for instance in graph["instances"]:
            part = self._part(instance.get("part_lcsc"))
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
            local._plane_rows(batch, self.pcb_features_list(ref_id)),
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
        ) + self.pcb_fixed_copper_list(board_id)

    def pcb_route_status(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        batch = self._batch()
        graph = local.batch_to_graph(batch, footprints=self._graph_footprints())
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
        return self.ref_id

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
        if kind != "pcb" or id not in (self.ref_id, self.design.slug):
            return None
        meta = copy.deepcopy(self.design.board.get("meta") or {})
        if self.design.last_place is not None:
            meta["last_place"] = copy.deepcopy(self.design.last_place)
        if (self.design.routes or {}).get("last_route") is not None:
            meta["last_route"] = copy.deepcopy(self.design.routes["last_route"])
        return SimpleNamespace(
            id=self.ref_id,
            kind="pcb",
            public_id=self.design.slug,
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


class RecordsRequired(RuntimeError):
    """A read needs a host record service which was not supplied."""


class DocumentRefs:
    """The slug resolver's reads, restricted to live document designs."""

    def __init__(self, documents: Designs, hub: Any):
        self.documents = documents
        self.hub = hub

    def emit_hint(self, hint: Any) -> None:
        self.hub.emit_hint(hint)

    def get_ref(self, *, kind: str, id: str | int) -> SimpleNamespace | None:
        slug = self.documents.slug_of(id) if isinstance(id, int) else id
        if slug is None:
            return None
        number = self.documents.thing(slug)
        if number is None or (isinstance(id, int) and number != id):
            return None
        if self.documents.revision(f"{slug}/design.json") is None:
            return None
        return SimpleNamespace(id=number, slug=slug)

    def list_refs(
        self,
        *,
        kind: str,
        order_by: str,
        limit: int,
        id_min: int = 0,
        id_max: int | None = None,
    ) -> list[Any]:
        numbers = (self.documents.thing(slug) for slug in list_designs(self.documents))
        matches = sorted(
            (
                n
                for n in numbers
                if n is not None and n >= id_min and (id_max is None or n <= id_max)
            ),
            reverse=order_by == "id_desc",
        )
        return [SimpleNamespace(id=n) for n in matches[:limit]]


class _BlankLogTime:
    """An empty timestamp cell for the host event renderer of a document log."""

    tzinfo = None

    def strftime(self, format: str) -> str:
        return ""


class BoardGraphReader(DesignReader):
    """The job and hook graph, using the pins declared in the design."""

    def _graph_footprints(self) -> dict[str, dict[str, Any]]:
        # The design contains its declared pins. The footprint currently in
        # the catalogue can change after the design was authored.
        return {}

    def as_job_graph(self, graph: dict[str, Any]) -> dict[str, Any]:
        # The placement manifest hashes pcb_graph. The slug and the last
        # place/route summaries belong to the design ref, not the board row.
        meta = graph["board"]["meta"]
        for key in ("slug", "last_place", "last_route"):
            meta.pop(key, None)
            for authored in (self.design.board.get("meta"), self.design.board_meta):
                if authored and key in authored:
                    meta[key] = authored[key]
        for instance in graph["instances"]:
            instance.pop("label_spot", None)
            instance.pop("supply", None)
        return graph


class ViewReader(BoardGraphReader):
    """The read surface of one get, addressed by the design's thing number."""

    def __init__(
        self,
        design: Design,
        ref_id: int,
        catalog: Catalog,
        records: Any,
        documents: Designs,
    ):
        super().__init__(design)
        self.ref_id = ref_id
        self.catalog = catalog
        self.records = records
        self.documents = documents

    def _part(self, number: str | None) -> Mapping[str, Any]:
        return (pcb_catalog.part(number) or {}) if number else {}

    def _records(self, method: str) -> Any:
        if self.records is None:
            raise RecordsRequired(f"{method} requires the host's records store")
        return getattr(self.records, method)

    def tags_for(self, ref_id: int) -> list[Any]:
        return self._records("tags_for")(ref_id)

    def pcb_load(self, ref_id: int) -> dict[str, Any]:
        graph = self.pcb_graph(ref_id)
        batch = self._batch()
        components = {c["refdes"]: c for c in batch.get("components", [])}
        for index, inst in enumerate(graph["instances"], 1):
            inst.update(instance_id=index, note=components[inst["refdes"]].get("note"))
        nets = {n["name"]: n for n in batch.get("nets", [])}
        for index, net in enumerate(graph["nets"], 1):
            net.update(net_id=index, note=nets.get(net["name"], {}).get("note"))
            net["width_mm"] = rows.first_present(
                nets.get(net["name"], {}), "width_mm", "width"
            )
            net["fanout"] = len(net["members"])
        graph["nets"].sort(key=lambda n: (-n["fanout"], n["name"]))
        return graph

    def fetch_refs_by_ids(self, ids: Iterable[int]) -> dict[int, Any]:
        ids = set(ids)
        others = ids - {self.ref_id}
        found = self._records("fetch_refs_by_ids")(others) if others else {}
        if self.ref_id in ids:
            found[self.ref_id] = self.get_ref(kind="pcb", id=self.ref_id)
        return found

    def get_ref(self, *, kind: str, id: int | str):
        if kind != "pcb":
            return self._records("get_ref")(kind=kind, id=id)
        if id not in (self.ref_id, self.design.slug):
            return None
        ref = super().get_ref(kind=kind, id=id)
        created_at = updated_at = None
        if self.documents.history:
            prefix = self.design.slug + "/"
            board = self.documents.versions(prefix + DESIGN)
            latest = self.documents.versions(prefix + LOG) or board
            created_at = board[-1].at if board else None
            updated_at = latest[0].at if latest else None
        return SimpleNamespace(
            **vars(ref),
            parent_id=None,
            prio=None,
            provider=None,
            set_by=None,
            year=None,
            created_at=created_at,
            updated_at=updated_at,
            retired_at=None,
            auto_refresh_days=None,
            refreshed_at=None,
        )

    def recent_refs(
        self, kinds: list[str], *, parent_id: int | None = None, limit: int = 30
    ) -> list[Any]:
        return self._records("recent_refs")(kinds, parent_id=parent_id, limit=limit)

    def links_for(self, ref_id: int, **kwargs: Any) -> list[Any]:
        return self._records("links_for")(ref_id, **kwargs)

    def pcb_net_members(self, ref_id: int, name: str) -> dict[str, Any] | None:
        return next(
            (n for n in self.pcb_graph(ref_id)["nets"] if n["name"] == name), None
        )

    def pcb_instance_neighbors(self, ref_id: int, refdes: str) -> dict[str, Any] | None:
        graph = self.pcb_graph(ref_id)
        inst = next((i for i in graph["instances"] if i["refdes"] == refdes), None)
        if inst is None:
            return None
        pins = [
            {**p, "net": None, "neighbors": []}
            for p in graph["unconnected"]
            if p["refdes"] == refdes
        ]
        for net in graph["nets"]:
            members = net["members"]
            neighbors = sorted({m["refdes"] for m in members} - {refdes})
            pins.extend(
                {**m, "net": net["name"], "neighbors": neighbors}
                for m in members
                if m["refdes"] == refdes
            )
        for pin in pins:
            pin.setdefault("pad", None)
        number = inst.get("part_lcsc")
        part_ref = self.catalog.record(number) if number else None
        return {
            **inst,
            "pins": sorted(pins, key=lambda p: p["pin"]),
            "selection_decisions": self._decisions(part_ref)
            if part_ref is not None
            else [],
        }

    def _decisions(self, part_ref: int) -> list[dict[str, Any]]:
        selected = {}
        for link in self.links_for(part_ref, direction="in"):
            if link.relation not in ("selects", "rejects"):
                continue
            record = self.get_ref(kind="memory", id=link.src_ref_id)
            if record is None or any(
                (edge.dst_ref_id == record.id and edge.relation == "supersedes")
                or (edge.src_ref_id == record.id and edge.relation == "superseded-by")
                for edge in self.links_for(record.id, direction="both")
            ):
                continue
            reason = (link.meta or {}).get("reason")
            selected[(link.relation, record.id, reason)] = dict(
                ref_id=record.id,
                title=record.title,
                relation=link.relation,
                reason=reason,
            )
        return sorted(
            selected.values(), key=lambda d: (d["relation"] != "selects", d["ref_id"])
        )

    def pcb_routes_get(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        return copy.deepcopy((_current_routes(self.design) or {}).get("routes") or {})

    def pcb_notes_list(self, ref_id: int) -> list[dict[str, Any]]:
        self._one(ref_id)
        return [
            {
                **note,
                "created_at": _time(note.get("at")),
                "about": note.get("about") or [],
                "re": note.get("re"),
                "origin": note.get("origin"),
            }
            for note in self.design.notes
        ]

    @staticmethod
    def _pins(graph):
        return [
            *graph["unconnected"],
            *(pin for net in graph["nets"] for pin in net["members"]),
        ]

    def pcb_handles(self, ref_id: int) -> dict[str, Any]:
        graph = self.pcb_graph(ref_id)
        pins = {}
        for pin in self._pins(graph):
            pins.setdefault(pin["refdes"], []).append(pin["pin"])
        return dict(
            parts=[i["refdes"] for i in graph["instances"]],
            pins={k: sorted(v) for k, v in pins.items()},
            nets=[n["name"] for n in graph["nets"]],
            features=sorted({f["ftype"] for f in self.pcb_features_list(ref_id)}),
        )

    def events_for(
        self, ref_id: int, *, source: str | None = None, limit: int = 50
    ) -> list[SimpleNamespace]:
        self._one(ref_id)
        events = []
        for row in reversed(self.design.log):
            if row["op"] == "convert" and "version" in row:
                continue  # Migration preserves the source event view.
            if source is not None and row.get("source") != source:
                continue
            if len(events) >= limit:
                break
            at = _time(row.get("at"))
            payload = row.get("payload") or {
                key: row[key] for key in ("before", "after") if key in row
            }
            events.append(
                SimpleNamespace(
                    event=row["op"],
                    ts=at if at is not None else _BlankLogTime(),
                    source=row.get("source") or "",
                    payload=payload,
                    duration_ms=row.get("duration_ms"),
                    cost_usd=row.get("cost_usd"),
                )
            )
        return events

    def part_footprint_get(self, number: str) -> Mapping[str, Any] | None:
        return pcb_catalog.footprint(self.documents, number)

    def part_ref_id(self, number: str) -> int | None:
        return self.catalog.record(number)

    def parts_by_mpns(self, mpns: Iterable[str]) -> dict[str, list[tuple[str, str]]]:
        return {
            m.lower(): matches for m in mpns if (matches := pcb_catalog.with_mpn(m))
        }

    def parts_in_package(self, package: str) -> list[tuple[str, Mapping[str, Any]]]:
        return pcb_catalog.in_package(package)

    def part_footprints_many(self, numbers: Iterable[str]) -> dict[str, dict[str, Any]]:
        return {
            n: {
                "pads": fp.get("pads") or [],
                "pin_map": fp.get("pin_map") or {},
                "package": (pcb_catalog.part(n) or {}).get("package"),
            }
            for n in numbers
            if (fp := self.part_footprint_get(n)) is not None
        }

    def _numbers(self) -> list[str]:
        numbers = set()
        for component in self._batch().get("components", []):
            value = (
                component.get("part_lcsc")
                or component.get("part")
                or component.get("lcsc")
            )
            if value:
                numbers.add(str(rows.lcsc_id(value) or value).strip().upper())
        return sorted(numbers)

    def pcb_footprints_for(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        return {
            n: {
                key: fp.get(key) for key in ("pads", "pin_map", "centroid", "courtyard")
            }
            | {"holes": fp.get("holes") or [], "graphics": fp.get("graphics") or []}
            for n in self._numbers()
            if (fp := self.part_footprint_get(n)) is not None
        }

    def pcb_bom_availability(self, ref_id: int) -> list[dict[str, Any]]:
        result = []
        for index, inst in enumerate(self.pcb_graph(ref_id)["instances"], 1):
            number = inst["part_lcsc"]
            part = self._part(number)
            row = {
                k: part.get(k)
                for k in (
                    "mfr_part",
                    "basic",
                    "stock",
                    "price",
                    "params",
                    "ewma_stock",
                    "restock_count",
                    "package",
                    "datasheet_url",
                    "description",
                )
            }
            result.append(
                {
                    **row,
                    "component_id": index,
                    "part_lcsc": number,
                    "label": inst["label"],
                    "footprint": inst["footprint"],
                    "refdes": [inst["refdes"]],
                    "qty": 1,
                    "supply": inst.get("supply"),
                    "discontinued": bool(part.get("discontinued")),
                    "refreshed_at": (
                        _time(part.get("refreshed_at")) or pcb_catalog.download_time()
                    )
                    if part
                    else None,
                }
            )
        return result

    def pcb_bom_components(self, ref_id: int) -> list[dict[str, Any]]:
        return self.pcb_bom_availability(ref_id)

    def pcb_drc_run_freshness(self, ref_id, run_id):
        result = super().pcb_drc_run_freshness(ref_id, run_id)
        if result:
            result["recorded_at"] = _time(result["recorded_at"])
            if result["recorded_revision"] is None:
                stamp = design_ops.check_origins(self.design.log).get(run_id)
                if stamp:
                    result["recorded_revision"] = stamp[0]
        return result

    def pcb_drc_findings_latest(self, ref_id):
        return self.pcb_drc_previous_run(ref_id)

    def pcb_drc_run_stale(self, ref_id, run_id):
        fresh = self.pcb_drc_run_freshness(ref_id, run_id)
        return bool(fresh and fresh["stale"])

    def datasheet_states(self, ref_id: int) -> dict[str, dict[str, Any]]:
        self._one(ref_id)
        return self.part_datasheet_states(self._numbers())

    def part_datasheet_states(self, numbers):
        states = {}
        for number in numbers:
            part_id = self.part_ref_id(number)
            part = (
                self.get_ref(kind="part", id=part_id) if part_id is not None else None
            )
            sheets = []
            if part is not None:
                links = self.links_for(part.id, direction="in", relation="datasheet-of")
                sources = self.fetch_refs_by_ids({link.src_ref_id for link in links})
                for link in links:
                    sheet = sources.get(link.src_ref_id)
                    if sheet is not None and sheet.retired_at is None:
                        subtype = (sheet.meta or {}).get("subtype") or "datasheet"
                        priority = (
                            sheet.pdf_sha256 is not None,
                            subtype in ("datasheet", "reference-manual"),
                            link.created_at,
                            sheet.created_at,
                            sheet.id,
                        )
                        sheets.append((priority, sheet))
            sheet = max(sheets, key=lambda pair: pair[0])[1] if sheets else None
            states[number] = {
                "part_ref_id": part_id,
                "datasheet": (sheet.id, sheet.slug) if sheet else None,
                "pull": (part.meta or {}).get("datasheet_pull") if part else None,
            }
        return states

    def pcb_part_design_count(self, *, exclude_ref_id, part_lcsc, label, footprint):
        count = 0
        for slug in list_designs(self.documents):
            number = self.documents.thing(slug)
            if number is None or number == exclude_ref_id:
                continue
            other = load_design(self.documents, slug)
            for component in local._expand_generators(_kernel_batch(other)).get(
                "components", []
            ):
                part = rows.instance_row(component)
                if part["part_lcsc"] == part_lcsc and (
                    part_lcsc is not None
                    or (part["label"], part["footprint"]) == (label, footprint)
                ):
                    count += 1
                    break
        return count

    def component_role_categories(self) -> dict[str, Any]:
        return self._records("component_role_categories")()

    def trace_texts(self, home: int) -> list[str]:
        from precis_geom import trace_schema

        return (
            [] if self.design.trace is None else [trace_schema.dumps(self.design.trace)]
        )

    def bound_frames(
        self, ref_id: int
    ) -> tuple[dict[str, int | None], dict[str, int | None]]:
        from precis_pcb.frames import _frame_id

        self._one(ref_id)
        batch = self._batch()

        def frame(row):
            return _frame_id(row.get("frame", (row.get("meta") or {}).get("frame")))

        return (
            {c["refdes"]: frame(c) for c in batch.get("components", [])},
            {n["name"]: frame(n) for n in batch.get("nets", [])},
        )

    def pin_rows(self, ref_id: int) -> list[tuple[Any, ...]]:
        return [
            (p["refdes"], p["pin"], p.get("pad"), p["tags"], p["meta"])
            for p in self._pins(self.pcb_graph(ref_id))
        ]


class EditReader(ViewReader):
    """The handler's edit surface over a private copy of one loaded design."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._loaded_content = self._content_hash()

    def _content_hash(self):
        # Design's comparable fields cover every document, including checks
        # and notes outside the board revision. Compare their JSON values.
        return content_hash(
            {f.name: getattr(self.design, f.name) for f in fields(Design) if f.compare}
        )

    def pcb_set_board_phase(self, ref_id, phase):
        self._one(ref_id)
        self.design.phase = phase

    def pcb_set_board_profile(self, ref_id, profile):
        self._one(ref_id)
        if profile == "prod":
            self.design.board.pop("profile", None)
        else:
            self.design.board["profile"] = profile

    def pcb_write_drc_findings(
        self, board_id, run_id, findings, *, pads_only=False, phase=None, scope="full"
    ):
        self.at = datetime.now(UTC).isoformat()
        for check in self.design.checks:
            if check.get("phase") in (phase, None):
                # The database retains one baseline per phase. It keeps the
                # findings of superseded runs, but drops their revision and scope.
                check.update(phase=None, scope="full", routes=None)
                check["for"] = None
        super().pcb_write_drc_findings(
            board_id, run_id, findings, pads_only=pads_only, phase=phase, scope=scope
        )

    def pcb_move_instance(self, ref_id, refdes, **changes):
        self._one(ref_id)
        part = next(
            (
                p
                for p in self.design.board.get("components", [])
                if p["refdes"] == refdes
            ),
            None,
        )
        if part is None:
            return False
        for key, value in {**changes.pop("meta", {}), **changes}.items():
            row = self.design.poses.setdefault(refdes, {}) if key in POSE_KEYS else part
            if value is None or (key in ("fixed_side", "group_fixed") and not value):
                row.pop(key, None)
            else:
                row[key] = value
        pose = self.design.poses.get(refdes)
        if pose and pose.get("x") is not None and pose.get("y") is not None:
            pose.setdefault("rot", 0.0)
            pose.setdefault("layer", "top")
        if not pose:
            self.design.poses.pop(refdes, None)
        return True

    def pcb_move_groups(
        self, ref_id, board_id, poses, *, transforms, rip_nets, lock=None
    ):
        ripped = [net for net in rip_nets if self.pcb_rip_route(ref_id, net)]
        for rd, x, y, rot in poses:
            if not self.pcb_move_instance(ref_id, rd, x=x, y=y, rot=rot):
                raise ValueError(f"pcb instance {rd!r} not found")
        if lock:
            self.pcb_move_instance(ref_id, lock[0], fixed=lock[1])
        for names, pivot, target, theta in transforms:
            self.design.fixed_copper = sorted(
                [
                    geom.rigid_transform_geom(
                        row, pivot=pivot, target=target, dtheta_deg=theta
                    )
                    if row.get("generator_name") in names
                    else row
                    for row in self.design.fixed_copper
                ],
                key=canonical_json,
            )
        return ripped

    def pcb_nets_with_router_copper(self, board_id):
        return {
            r["net"]
            for r in self.pcb_copper_list(board_id)
            if not r.get("fixed") and r.get("net")
        }

    def pcb_assign_plane(self, ref_id, layer, net, *, priority):
        if not any(n["name"] == net for n in self.pcb_graph(ref_id)["nets"]):
            return False
        design_ops.assign_plane(self.design, layer, net, priority)
        return True

    def pcb_judged_tx(self):
        # The judge edits a private design. Only commit() publishes it.
        return nullcontext()

    def pcb_set_class_rules(self, ref_id, name, rules, *, conn):
        self._one(ref_id)
        validate_class_voltage(name, rules)
        routes = _current_routes(self.design)
        self.design.board.setdefault("net_classes", {})[name] = copy.deepcopy(rules)
        if routes is not None:
            routes["for"] = self.design.revision()

    def pcb_rip_route(self, ref_id, net, *, conn=None):
        self._one(ref_id)
        routes = _current_routes(self.design)
        if routes is None or net not in routes["routes"]:
            return False
        design_ops.rip_route(routes, net)
        row = routes["routes"][net]
        if row.get("meta"):
            row.update(tree=[], topology=[], layer_assign=[])
        else:
            del routes["routes"][net]
        if (
            not any(routes.get(k) for k in ("routes", "planes", "copper"))
            and routes.get("last_route") is None
        ):
            self.design.routes = None
        return True

    def commit(
        self,
        before: str,
        op: str,
        *,
        footprint_replaced: bool = False,
        turn: str | None = None,
    ) -> None:
        design = self.design
        revision = design.revision()
        if design.routes is not None and design.routes["for"] == before:
            design.routes["for"] = revision
        routes = design.routes_document()
        routed = content_hash(routes) if routes is not None else None
        # An export clears stale stamps. Retain their provenance so a return
        # to exactly the checked design and copper makes the run current again.
        origins = design_ops.check_origins(design.log)
        lost = {}
        for check in design.checks:
            if footprint_replaced:
                # The table revision includes the cache row's fetched_at.
                # A board edit or undo cannot restore that catalogue state.
                if check["for"] is not None:
                    lost[check["run"]] = [check["for"], check["routes"]]
                elif check["run"] in origins:
                    lost[check["run"]] = origins[check["run"]]
                check.update({"for": None, "routes": None})
                continue
            if check.get("phase") is None and check is not design.checks[-1]:
                continue
            run = check["run"]
            stamp = origins.get(run)
            if check["for"] is not None:
                stamp = [check["for"], check["routes"]]
                if stamp != [revision, routed]:
                    lost[run] = stamp
            if stamp:
                design_ops.project_check(check, stamp, revision, routed)
        if (
            turn is None
            and not lost
            and revision == before
            and design.stored is not None
            and self._content_hash() == self._loaded_content
        ):
            require_current_documents(self.documents, design)
            return
        write_design(
            self.documents,
            design,
            expect=before,
            op=op,
            turn=turn,
            at=datetime.now(UTC).isoformat(),
            check_stamps=lost,
        )
        self._loaded_content = self._content_hash()


def _time(value: str | datetime | None) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else value
