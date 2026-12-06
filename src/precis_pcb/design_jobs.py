"""One job's private view of the design, published at its write boundaries."""

from contextlib import contextmanager
from datetime import UTC, datetime

from precis_pcb.design_edits import OperationEdit
from precis_pcb.design_files import DesignError, load_design
from precis_pcb.design_reader import EditReader


def _publish_unit(edit, op):
    EditReader.commit(edit, edit.before, op)
    edit.before = edit.design.revision()


class ArgumentEdit(OperationEdit):
    def pcb_instance_neighbors(self, ref_id, refdes):
        row = super().pcb_instance_neighbors(ref_id, refdes)
        if row is None:
            return None
        return {
            **{
                k: row[k]
                for k in (
                    "refdes",
                    "part_lcsc",
                    "part_description",
                    "selection_decisions",
                )
            },
            "pins": [
                {k: p.get(k) for k in ("pin", "pad", "tags", "net", "neighbors")}
                for p in row["pins"]
            ],
        }

    def pcb_net_members(self, ref_id, name):
        row = next(
            (r for r in self.pcb_load(ref_id)["nets"] if r["name"] == name), None
        )
        if row is None:
            return None
        return {
            **{
                k: row.get(k)
                for k in (
                    "name",
                    "net_class",
                    "est_current_a",
                    "width_mm",
                    "working_voltage_v",
                    "edge_rate_v_per_ns",
                    "impedance_ohm",
                    "function_hint",
                )
            },
            "members": [
                {k: p[k] for k in ("refdes", "pin", "tags")} for p in row["members"]
            ],
        }

    def pcb_features_of_type(self, ref_id, ftype):
        from precis_pcb.design_batch import _jsonb_order

        return [
            {
                k: _jsonb_order(f[k])
                for k in ("ftype", "x", "y", "rot", "layer", "geom", "note")
            }
            for f in self.pcb_features_list(ref_id)
            if f["ftype"] == ftype
        ]

    def pcb_net_ids(self, ref_id):
        return {r["name"]: r["net_id"] for r in self.pcb_load(ref_id)["nets"]}

    def _route_result(self):
        if self.design.routes is None:
            self.design.routes = {"copper": [], "planes": [], "routes": {}}
        self.design.routes["for"] = self.design.revision()
        return self.design.routes

    def pcb_copper_replace(self, board_id, rows, *, conn):
        from precis_pcb.docstore import canonical_json

        names = {i: name for name, i in self.pcb_net_ids(board_id).items()}
        self._route_result()["copper"] = sorted(
            (
                dict(
                    ctype=r["ctype"],
                    layer=r["layer"],
                    net=names[r["net_id"]],
                    **r["geom"],
                )
                for r in rows
            ),
            key=canonical_json,
        )
        return len(rows)


class JobEdit(ArgumentEdit):
    @classmethod
    def for_number(cls, host, records, number):
        docs = host.documents()
        slug = docs.slug_of(number)
        if slug is None or docs.revision(f"{slug}/board.json") is None:
            return None
        try:
            design = load_design(docs, slug)
        except DesignError:
            if (
                docs.revision(f"{slug}/board.json") is None
                or docs.thing(slug) != number
            ):
                return None
            raise
        if docs.thing(slug) != number:
            return None
        return cls.bind(host, records, docs, design, number, True)

    def pcb_write_drc_findings(self, *args, **kwargs):
        super().pcb_write_drc_findings(*args, **kwargs)
        _publish_unit(self, "review")

    def checklist_verdict_insert(self, **fields):
        return self._records("checklist_verdict_insert")(**fields)

    def pcb_graph(self, ref_id):
        graph = super().pcb_graph(ref_id)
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

    def pcb_load(self, ref_id):
        design = super().pcb_load(ref_id)
        parts = {c["refdes"]: c for c in self.design.board["components"]}
        for instance in design["instances"]:
            part = parts.get(instance["refdes"], {})
            instance.update({k: part[k] for k in ("label_spot", "supply") if k in part})
        return design

    def pcb_note_insert(self, ref_id, **note):
        self._one(ref_id)
        self.design.notes.append(dict(note, at=datetime.now(UTC).isoformat()))
        _publish_unit(self, "argue")

    def pcb_move_instance(self, ref_id, refdes, *, conn=None, meta=None, **changes):
        # The table export omits the preferred_snap annotation. Its coordinates
        # have already been written by the placement transaction.
        meta = {k: v for k, v in (meta or {}).items() if k != "preferred_snap"}
        moved = super().pcb_move_instance(
            ref_id, refdes, conn=conn, meta=meta, **changes
        )
        if conn is None:
            _publish_unit(self, "place")
        return moved

    def pcb_netlist_snapshot_write(
        self, board_id, *, content_hash, pins, prior, meta, conn
    ):
        self._one(board_id)
        # The export represents the latest resolved netlist.
        self.design.snapshots = [
            dict(
                content_hash=content_hash,
                pins=pins,
                prior=prior,
                meta=meta,
                at=datetime.now(UTC).isoformat(),
            )
        ]

    def pcb_measures_mark_snapped(self, ref_id, snapped):
        self._one(ref_id)
        measures = list(self.design.board.get("measures", []))
        for output in (self.design.generated or {}).values():
            measures.extend(output["measures"])
        for number, measure in enumerate(measures, 1):
            if measure.get("metric") == "align":
                meta = measure.setdefault("meta", {})
                if number in snapped:
                    meta["snapped"] = True
                else:
                    meta.pop("snapped", None)
                if not meta:
                    measure.pop("meta")
        _publish_unit(self, "place")

    def pcb_routes_write(self, ref_id, board_id, rows, *, conn):
        net_ids = self.pcb_net_ids(ref_id)
        routes = self._route_result()["routes"]
        written = 0
        for net, row in rows.items():
            if net in net_ids:
                routes[net] = {
                    "status": row.get("status") or "unrouted",
                    "fail": row.get("fail"),
                    "meta": row.get("meta") or {},
                    **{
                        k: row.get(k) or []
                        for k in ("tree", "topology", "layer_assign")
                    },
                }
                written += 1
        return written

    def pcb_last_route_merge(self, ref_id, updates, *, conn):
        routes = self._route_result()
        previous = routes.get("last_route")
        routes["last_route"] = {
            **(previous if isinstance(previous, dict) else {}),
            **updates,
        }


def selectable_rows(design):
    # Only object handles are used: vias, silkscreen, outline, fiducials.
    # build() uses the instance and net identities for their owners.
    instances = [dict(i, component_id=i["instance_id"]) for i in design["instances"]]
    return dict(
        pcb_instances=instances,
        pcb_components=instances,
        pcb_nets=design["nets"],
        pcb_pins=[],
    )


@contextmanager
def write_unit(store, op):
    if isinstance(store, JobEdit):
        # A non-null token keeps moves in the transaction's one write.
        yield store
        _publish_unit(store, op)
    else:
        with store.tx() as conn:
            yield conn
