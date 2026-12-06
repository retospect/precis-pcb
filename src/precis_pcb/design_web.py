"""One page's private copy of a design and its selection rows."""

from contextlib import contextmanager, nullcontext
from copy import copy, deepcopy
from datetime import UTC, datetime

from precis_pcb.design_files import HEAD, LOG, Design
from precis_pcb.design_jobs import ArgumentEdit, selectable_rows
from precis_pcb.design_reader import EditReader
from precis_pcb.docstore import BadName, check_name


class PageEdit(ArgumentEdit):
    _chat_history: tuple[str | None, dict[str, int]] | None = None

    @classmethod
    def open(cls, host, records, slug):
        try:
            check_name(slug)
        except BadName:
            # Unknown URL slugs are missing records even when the spelling
            # cannot name a document.
            return cls.bind(
                host,
                records,
                host.documents(),
                Design(slug, slug, {"components": [], "nets": [], "connections": []}),
                0,
                False,
            )
        return super().open(host, records, slug)

    @property
    def chunks(self):
        return self.records.chunks

    def applied_turns(self) -> dict[str, int]:
        """Number applied proposals in order, through the change this page loaded."""
        source = HEAD if self.documents.history else LOG
        loaded = (self.design.stored or {}).get(source)
        if self._chat_history is not None and self._chat_history[0] == loaded:
            return self._chat_history[1]
        turns = []
        if self.documents.history and loaded is not None:
            name = f"{self.design.slug}/{HEAD}"
            revision = loaded
            for version in self.documents.versions(name):
                if version.revision == revision:
                    head = self.documents.read(name, revision).json
                    if "turn" in head:
                        turns.append(head["turn"])
                    revision = head["previous"]
                    if revision is None:
                        break
            turns.reverse()
        elif not self.documents.history:
            turns = [
                turn
                for line in self.design.log
                if isinstance(turn := line.get("turn"), str)
            ]
        applied = {turn: number for number, turn in enumerate(turns, 1)}
        self._chat_history = loaded, applied
        return applied

    def require_current(
        self, message="shown PCB snapshot changed; reload and select again"
    ):
        if self.documents.revision(self.design.slug + "/head.json") != (
            self.design.stored or {}
        ).get("head.json"):
            raise ValueError(message)

    def get_ref(self, *, kind, id, conn=None, **options):
        if kind == "pcb":
            return super().get_ref(kind=kind, id=id)
        return self.records.get_ref(kind=kind, id=id, conn=conn, **options)

    def related_targets(self, number):
        return sorted(
            (edge.dst_ref_id,)
            for edge in self.records.links_for(
                number, direction="out", relation="related-to"
            )
            if edge.src_ref_id == number and edge.relation == "related-to"
        )

    def trial(self):
        reader = copy(self)
        reader.design = deepcopy(self.design)
        return reader

    @contextmanager
    def guard_move(self, op):
        # The authorized change is one pose. Apply just that edit on a
        # second copy, including the usual pose defaults and route stamp.
        expected = self.trial()
        EditReader.pcb_move_instance(
            expected,
            self.ref_id,
            op["refdes"],
            **{k: op[k] for k in ("x", "y", "rot", "fixed") if k in op},
        )
        expected.carry_routes()
        yield
        if self.design != expected.design:
            raise ValueError(
                "move changes collateral/group/router/annotation state; refused"
            )

    def pcb_note_insert(self, ref_id, *, re=None, origin="user", **note):
        self._one(ref_id)
        self.design.notes.append(
            dict(note, re=re, origin=origin, at=datetime.now(UTC).isoformat())
        )
        EditReader.commit(self, self.before, "note")

    def pcb_view_tx(self):
        return nullcontext()

    def latest_job(self, job_type):
        # The SQL filters by params.pcb_ref_id, independent of parent_id.
        # Keyset pagination preserves descending ref_id order.
        upper = None
        while jobs := self.records.list_refs(
            kind="job", order_by="id_desc", id_max=upper, limit=128
        ):
            for job in jobs:
                meta = job.meta or {}
                params = meta.get("params")
                if (
                    meta.get("job_type") == job_type
                    and isinstance(params, dict)
                    and str(params.get("pcb_ref_id")) == str(self.ref_id)
                ):
                    return (
                        job.id,
                        meta.get("failure_class"),
                        meta.get("error"),
                        job.created_at,
                    )
            upper = jobs[-1].id - 1
        return None

    def view_rows(self):
        design = self.pcb_load(self.ref_id)
        tables = selectable_rows(design)
        batch = self._batch()
        parts = {c["refdes"]: c for c in batch.get("components", [])}
        tables["pcb_components"] = [
            {
                **parts[i["refdes"]],
                "component_id": i["instance_id"],
                "part_lcsc": i.get("part_lcsc"),
            }
            for i in tables["pcb_instances"]
        ]
        for row in tables["pcb_instances"]:
            # capture_raw used PostgreSQL's JSON spelling of integral doubles.
            for key in ("x", "y", "rot"):
                value = row[key]
                if isinstance(value, float) and value.is_integer():
                    row[key] = int(value)
            component = parts[row["refdes"]]
            row["meta"] = {
                **(component.get("meta") or {}),
                **{
                    k: component[k]
                    for k in ("group", "frame")
                    if component.get(k) is not None
                },
            }
        owners = {i["refdes"]: i["instance_id"] for i in tables["pcb_instances"]}
        wires = {
            (pin["refdes"], pin["pin"]): net["net_id"]
            for net in design["nets"]
            for pin in net["members"]
        }
        connections = []
        for pin in sorted(self._pins(design), key=lambda p: (p["refdes"], p["pin"])):
            key = pin["refdes"], pin["pin"]
            number = len(tables["pcb_pins"]) + 1
            owner = owners[key[0]]
            tables["pcb_pins"].append(
                dict(pin, pin_id=number, name=key[1], component_id=owner)
            )
            if key in wires:
                connections.append(
                    dict(pin_id=number, instance_id=owner, net_id=wires[key])
                )
        tables["pcb_netconns"] = connections
        tables["pcb_local_footprints"] = batch.get("footprints") or []
        numbers = self._numbers()
        tables["part_footprints"] = [
            dict(fp, lcsc=n)
            for n in numbers
            if (fp := self.catalog.footprint(n)) is not None
        ]
        tables["parts"] = [dict(self._part(n), lcsc=n) for n in numbers]
        return tables


class ImportEdit(PageEdit):
    """The importer creates the board in one transaction, then writes its pours."""

    @contextmanager
    def tx(self):
        yield self
        # Each import transaction owns a put, even if the caller reuses
        # this edit for another update to the same design.
        self.committed = False
        self.publish(None, None)
        self.before = self.design.revision()

    def pcb_apply(self, **batch):
        ref, created, counts = super().pcb_apply(
            **batch,
            measures=[],
            generators=[],
            seeded=[],
            mapped=[],
            ignored={},
            applied={},
        )
        # Record the same verdict as the table apply for the instances in
        # this batch, while both the local and catalogue footprints are known.
        from precis_pcb.store_ops import footprint_differ

        local = self.pcb_local_footprints_for(self.ref_id)
        applied = {c["refdes"] for c in batch["components"]}
        for part in self.design.board["components"]:
            if part["refdes"] not in applied or not part.get("part"):
                continue
            fp = local.get(part.get("footprint"))
            if fp is not None:
                cached = self.catalog.footprint(part["part"])
                if cached is None:
                    part["local_fp_lcsc"] = "uncached"
                elif why := footprint_differ(fp, cached):
                    part.update(local_fp_lcsc="differ", local_fp_diff=why)
                else:
                    part["local_fp_lcsc"] = "match"
        counts.update(
            instances=len(batch["components"]),
            pins=sum(len(c.get("pins", [])) for c in batch["components"]),
        )
        return ref, created, counts

    def pcb_backfill_part_lcscs(self, ref_id, components, *, conn):
        self._one(ref_id)
        parts = {c["refdes"]: c for c in self.design.board["components"]}
        count = 0
        for source in components:
            part = parts[source["refdes"]]
            number = str(source.get("part_lcsc") or "").strip().upper()
            label, meta = source.get("label"), source.get("part_meta")
            if part.get("part") is not None or not (number or label or meta):
                continue
            if number:
                part["part"] = number
            if label and part.get("label") in (None, part["refdes"]):
                part["label"] = label
            if meta:
                part.setdefault("part_meta", dict(meta))
            count += 1
        return count

    def footprint_users(self, names):
        return [
            (p["footprint"], str(p.get("part") or "").strip().upper())
            for p in self.design.board["components"]
            if p.get("footprint") in names
        ]

    @staticmethod
    def hole_measure_warnings(retired, features, measures):
        # A migrated feature operand is the fixed point export bound it to.
        holes = [
            ([f["x"], f["y"]], f["geom"]["part"])
            for f in features
            if f["feature_id"] in retired
            and f.get("x") is not None
            and f.get("y") is not None
        ]
        warnings = []
        for measure in measures:
            for point, part in holes:
                if {"point": point} in measure["operands"]:
                    warnings.append(
                        f"measure {measure['metric']} uses point {point}, the retired hole of "
                        f"part {part}: the hole now rides the footprint; "
                        "the measure keeps its fixed point and may be redundant"
                    )
        return warnings

    def drop_local_footprints(self, names):
        board = self.design.board
        board["footprints"] = [f for f in board["footprints"] if f["name"] not in names]
        if not board["footprints"]:
            del board["footprints"]

    def pcb_ensure_board(self, ref_id, *, conn):
        return self.ref_id

    def pcb_set_stackup(self, board_id, stackup, *, conn):
        super().pcb_set_stackup(board_id, stackup, preset=None, sides=None)

    def pcb_assign_plane(self, ref_id, layer, net, *, conn):
        return super().pcb_assign_plane(ref_id, layer, net, priority=None)

    def pcb_fixed_copper_put(
        self, ref_id, board_id, name, generator, version, rows, *, conn
    ):
        self._one(ref_id)
        nets = set(self.pcb_net_ids(ref_id))
        for row in rows:
            if row.get("net") is not None and row["net"] not in nets:
                raise ValueError(f"unknown fixed copper net {row['net']!r}")
        self._append_fixed_copper(name, generator, version, rows, 1)
        return len(rows)

    def pcb_copper_replace(self, board_id, rows):
        count = super().pcb_copper_replace(board_id, rows, conn=None)
        EditReader.commit(self, self.before, "put")
        return count

    def link_known(self):
        states = self.part_datasheet_states(self._numbers())
        missing = {
            n: s["part_ref_id"]
            for n, s in states.items()
            if s["part_ref_id"] and not s["datasheet"]
        }
        if not missing:
            return 0
        sheets = self.records.list_refs(kind="datasheet", order_by="id_asc", limit=None)
        linked = 0
        for n, pid in missing.items():
            url = self._part(n).get("datasheet_url")
            for sheet in sheets:
                meta = sheet.meta or {}
                if meta.get("part_lcsc") == n or (
                    url and meta.get("source_url") == url
                ):
                    self.records.add_link(
                        src_ref_id=sheet.id,
                        dst_ref_id=pid,
                        relation="datasheet-of",
                        set_by="system",
                    )
                    linked += 1
                    break
        return linked
