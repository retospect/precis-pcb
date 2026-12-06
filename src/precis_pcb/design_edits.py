"""Handler operations on a privately loaded design."""

from collections import Counter
from typing import Any

from precis.errors import NotFound
from precis_pcb import CAP_DIELECTRIC_RANK, PIN_CURRENT_ROLES, PIN_ETYPES, design_ops
from precis_pcb import padplace as pcb_padplace
from precis_pcb.design_batch import BatchEdit, apply_features
from precis_pcb.docstore import DocumentMissing

#: ``op='pins'`` (me692814 slice 2) — the
#: pin-annotation dict's allowed keys. ``pad`` is deliberately absent:
#: pad binding stays with the canonical-pad rule — this op edits a
#: pin's SEMANTICS (what the ERC rules read), never its geometry, and
#: ``tags``/``description``/``note`` stay authoring-time fields.
_PIN_PATCH_KEYS = frozenset(
    {
        "name",
        "etype",
        "rail",
        "max_voltage_v",
        "vih",
        "vil",
        "max_current_a",
        "est_current_a",
        "fmax_hz",
        "current_role",
        "nc",
        "unused",
        "must_terminate",
        "min_dielectric",
        "source",
        "assume",
    }
)

#: ``op='pins'`` keys that are numbers when present.
_PIN_PATCH_NUMERIC = (
    "max_voltage_v",
    "vih",
    "vil",
    "max_current_a",
    "est_current_a",
    "fmax_hz",
)

#: ``op='pins'`` keys stored verbatim in ``pcb_pins.meta``.
#: ``min_dielectric`` (slice 3) is the design-layer stand-in for the
#: part fact's ``dielectric ≥`` — declared on the CONSUMER's pin
#: (e.g. an IC's ``power_in``), ``drc.check_passive_rating`` binds it
#: to every parsed capacitor on the pin's rail. ``fmax_hz`` +
#: ``assume`` (gr520810) are the first-use classification's
#: frequency fact and its datasheet-less provenance.
_PIN_PATCH_META = (
    "rail",
    "max_voltage_v",
    "vih",
    "vil",
    "max_current_a",
    "est_current_a",
    "fmax_hz",
    "current_role",
    "min_dielectric",
    "source",
    "assume",
)


def patch_pins(refdes, pins, by_name):
    updates = {}
    # Validate the WHOLE batch before writing — one bad name refuses
    # the call (same all-or-nothing discipline as _validate_pin_
    # declarations), and the error names the part's real pins.
    seen: set[str] = set()
    for p in pins:
        if not isinstance(p, dict):
            raise ValueError(
                f"component {refdes}: a pins[] entry must be a dict, got {p!r}"
            )
        name = str(p.get("name") or "").strip()
        if not name:
            raise ValueError(f"component {refdes}: a pins[] entry needs a name")
        bad_keys = set(p) - _PIN_PATCH_KEYS
        if bad_keys:
            raise ValueError(
                f"component {refdes}: pin {name!r} carries field(s) "
                f"{sorted(bad_keys)} — op='pins' annotates semantics "
                f"({sorted(_PIN_PATCH_KEYS)}); pad binding stays "
                "with the canonical-pad rule"
            )
        if name in seen:
            raise ValueError(
                f"component {refdes}: pin {name!r} annotated twice in "
                "one call — give each pin once"
            )
        seen.add(name)
        if name not in by_name:
            raise ValueError(
                f"component {refdes}: no pin {name!r} — the component's "
                f"pins are {sorted(by_name)}"
            )
        etype = p.get("etype")
        if etype is not None and str(etype).strip() not in PIN_ETYPES:
            raise ValueError(
                f"component {refdes}: pin {name!r} etype {etype!r} is "
                f"not in the ERC vocabulary {sorted(PIN_ETYPES)}"
            )
        role = p.get("current_role")
        if role is not None and str(role).strip() not in PIN_CURRENT_ROLES:
            raise ValueError(
                f"component {refdes}: pin {name!r} current_role "
                f"{role!r} is not in {sorted(PIN_CURRENT_ROLES)}"
            )
        diel = p.get("min_dielectric")
        if diel is not None and str(diel).strip().lower() not in CAP_DIELECTRIC_RANK:
            raise ValueError(
                f"component {refdes}: pin {name!r} min_dielectric "
                f"{diel!r} is not a ranked dielectric class "
                f"({sorted(CAP_DIELECTRIC_RANK)})"
            )
        for key in _PIN_PATCH_NUMERIC:
            v = p.get(key)
            if v is not None and (
                isinstance(v, bool) or not isinstance(v, int | float)
            ):
                raise ValueError(
                    f"component {refdes}: pin {name!r} {key} must be a "
                    f"number, got {v!r}"
                )
    changed: list[str] = []
    unchanged: list[str] = []
    for p in pins:
        name = str(p["name"]).strip()
        tags0, meta0 = by_name[name]
        tags = list(tags0 or [])
        meta = dict(meta0 or {})
        if "etype" in p:
            # An explicit re-annotation REPLACES the etype tag (the op
            # is the pin editor; a same-value one is just idempotent),
            # and `etype: null` clears it.
            tags = [t for t in tags if t not in PIN_ETYPES]
            if p["etype"] is not None:
                tags.append(str(p["etype"]).strip())
        for marker in ("nc", "unused", "must_terminate"):
            if marker not in p:
                continue
            if p[marker]:
                meta[marker] = True
            else:
                meta.pop(marker, None)
        if meta.get("nc") and "nc" not in tags:
            tags.append("nc")
        if not meta.get("nc") and "nc" in tags:
            tags.remove("nc")
        for key in _PIN_PATCH_META:
            if key not in p:
                continue
            if p[key] is None:
                meta.pop(key, None)
            elif key == "min_dielectric":
                # Canonicalised to the rank table's keyspace so the
                # reader never case-folds.
                meta[key] = str(p[key]).strip().lower()
            elif key in ("rail", "current_role", "source"):
                meta[key] = str(p[key]).strip()
            else:
                meta[key] = p[key]
        if sorted(tags) == sorted(list(tags0 or [])) and meta == dict(meta0 or {}):
            unchanged.append(name)
            continue
        updates[name] = (tags, meta)
        changed.append(name)
    return {"refdes": refdes, "changed": changed, "unchanged": unchanged}, updates


def validate_rename(refdes, pins, old, new):
    if old not in pins:
        raise ValueError(
            f"component {refdes}: no pin {old!r} — its pins are {sorted(pins)}"
        )
    if new in pins:
        raise ValueError(
            f"component {refdes}: pin {new!r} already exists, so "
            f"{old!r} cannot take its name; remove {old!r} with "
            "op='pin_remove' and re-put its connection on "
            f"{new!r}"
        )


def validate_removal(refdes, pin, fp):
    if fp is not None and any(
        pcb_padplace.pad_label(pad, fp.get("pin_map") or {}) == pin
        for pad in fp.get("pads") or []
    ):
        raise ValueError(
            f"component {refdes}: pin {pin!r} is a pad of the cached "
            "footprint, not a ghost; mark it unused with op='pins' "
            f"(pins=[{{'name':{pin!r},'unused':true}}]) instead"
        )


def pin_topology(entries, a, b, side):
    key = "|".join(sorted((a, b)))
    entries = [
        e for e in entries if "|".join(sorted((e.get("a", ""), e.get("b", "")))) != key
    ]
    entries.append({"a": a, "b": b, "side": int(side)})
    return entries


#: The ``parts.params`` attribute names ``op='part'``'s value restamp
#: reads, in precedence order — the jlcparts/LCSC parametric spellings
#: ``normalize_jlcparts_row`` stores verbatim (the same names
#: ``pcb.passive._RES_PARAM_OHM_KEYS`` and ``bom_nudge._JLC_UNITS``
#: read). An IC/diode/connector row carries none of them. The .epro2
#: ATTR spellings differ — ``epro._PART_VALUE_KEYS``.
_CATALOG_VALUE_KEYS = (
    "Resistance",
    "Resistance (Ohms)",
    "Resistance(Ω)",
    "Capacitance",
    "Inductance",
    "Value",
)


def _catalog_part_value(params: dict[str, Any]) -> str | None:
    """The catalog row's value token for ``op='part'``'s restamp — the
    first non-empty ``parts.params`` attribute under
    :data:`_CATALOG_VALUE_KEYS`, else ``None`` (the stored value then
    keeps the same COALESCE rule the geometry fields get)."""
    for key in _CATALOG_VALUE_KEYS:
        v = params.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return str(v)
    return None


def _value_token_norm(token: str) -> str:
    """A value token's compare form — case-folded, minus one trailing
    unit suffix — so the label's ``2.7M`` matches the catalog's
    ``2.7MΩ`` while ``4.7k`` never reads as ``4.7`` (gr553735 review:
    the in-place label swap is token-bounded, not a substring hit)."""
    t = token.strip().lower()
    for unit in ("ohms", "ohm", "ω", "f", "h"):
        if t.endswith(unit) and len(t) > len(unit):
            return t[: -len(unit)]
    return t


def part_label(refdes, lcsc, label, value, stored_label, old_value, params):
    new_value = value if value is not None else _catalog_part_value(params)
    new_label = label
    label_warn = ""
    if label is None:
        if old_value and new_value and old_value != new_value:
            tokens = stored_label.split(" ")
            old_norm = _value_token_norm(old_value)
            for i, tok in enumerate(tokens):
                if _value_token_norm(tok) == old_norm:
                    tokens[i] = new_value
                    new_label = " ".join(tokens)
                    break
        if new_label is None and stored_label != refdes:
            if new_value:
                named = {_value_token_norm(t) for t in stored_label.split(" ")}
                if _value_token_norm(new_value) not in named:
                    label_warn = (
                        f"label {stored_label!r} kept — it does not name "
                        f"the bound part's value {new_value!r} "
                        "(hand-written label)"
                    )
            else:
                label_warn = (
                    f"catalog row {lcsc} names no value — stored value "
                    f"and label {stored_label!r} kept; the label may be "
                    "stale (label=/value= can set it)"
                )
    return new_value, new_label, label_warn


def cache_footprint(catalog, number, data):
    catalog.put_footprint(
        number,
        {
            "lcsc": number,
            **{
                k: data.get(k)
                for k in (
                    "pads",
                    "pin_map",
                    "centroid",
                    "courtyard",
                    "kicad_mod",
                    "raw",
                    "escape",
                    "source",
                )
            },
            "holes": data.get("holes") or [],
            "graphics": data.get("graphics") or [],
        },
    )


def designs_using_part(documents, number, exclude):
    from precis_pcb.design_files import list_designs, load_design

    return sorted(
        slug
        for slug in list_designs(documents)
        if documents.thing(slug) != exclude
        and any(
            str(c.get("part") or "").strip().upper() == number
            for c in load_design(documents, slug).board["components"]
        )
    )


class OperationEdit(BatchEdit):
    def __init__(self, *args):
        super().__init__(*args)
        self.pending_footprints = {}
        self.committed = False

    def commit(self, before, op, *, turn=None):
        # A queued operation publishes after validation and before its first
        # job. The common dispatch exit also handles no-job and replay paths.
        if not self.committed:
            replaced = (
                self.pending_footprints
                and not self.pending_footprints.keys().isdisjoint(self._numbers())
            )
            super().commit(before, op, footprint_replaced=bool(replaced), turn=turn)
            self.committed = True

    def part_footprint_get(self, number):
        if number in self.pending_footprints:
            return self.pending_footprints[number]
        return super().part_footprint_get(number)

    def part_footprint_put(self, number, data):
        self.pending_footprints[number] = data

    def __getattr__(self, method):
        if method in {
            "checklist_get",
            "checklist_assignment_live",
            "checklist_items_current",
            "checklist_verdicts_latest_for_target",
        }:
            return self._records(method)
        raise AttributeError(method)

    def _instance(self, refdes):
        for row in self.design.board["components"]:
            if row["refdes"] == refdes:
                return row
        raise NotFound(f"pcb {self.ref_id}: no live instance {refdes!r}")

    def pcb_patch_pins(self, ref_id, refdes, pins):
        rows = {p["name"]: p for p in self._instance(refdes).get("pins", [])}
        result, updates = patch_pins(
            refdes, pins, {n: (p.get("tags"), p.get("meta")) for n, p in rows.items()}
        )
        for name, (tags, meta) in updates.items():
            for key, value in (("tags", tags), ("meta", meta)):
                if value:
                    rows[name][key] = value
                else:
                    rows[name].pop(key, None)
        return result

    def _connections(self, refdes, pin):
        return [
            r
            for r in self.design.board["connections"]
            if r["refdes"] == refdes and r["pin"] == pin
        ]

    def pcb_pin_rename(self, ref_id, refdes, old, new):
        pins = {p["name"]: p for p in self._instance(refdes).get("pins", [])}
        if old not in pins and new in pins:
            links = self._connections(refdes, new)
            return {
                "status": "unchanged",
                "net": min((r["net"] for r in links), default=None),
            }
        validate_rename(refdes, pins, old, new)
        pins[old]["name"] = new
        links = self._connections(refdes, old)
        for link in links:
            link["pin"] = new
        self.design.board["connections"].sort(
            key=lambda r: (r["net"], r["refdes"], r["pin"])
        )
        return {
            "status": "renamed",
            "net": min((r["net"] for r in links), default=None),
        }

    def pcb_pin_remove(self, ref_id, refdes, pin):
        component = self._instance(refdes)
        pins = {p["name"]: p for p in component.get("pins", [])}
        if pin not in pins:
            if self._was_removed(refdes, pin):
                return {"status": "unchanged", "net": None}
            raise ValueError(
                f"component {refdes}: no pin {pin!r} — its pins are {sorted(pins)}"
            )
        fp = self._resolved_fp(component, self.pcb_local_footprints_for(ref_id))
        validate_removal(refdes, pin, fp)
        component["pins"].remove(pins[pin])
        links = self._connections(refdes, pin)
        for link in links:
            self.design.board["connections"].remove(link)
        return {
            "status": "removed",
            "net": min((r["net"] for r in links), default=None),
        }

    def _was_removed(self, refdes, pin):
        # A pin retired on this lineage is absent from the current batch.
        if self.design.head is None or not self.documents.history:
            return False
        head = self.documents.read(
            self.design.slug + "/head.json", self.design.stored["head.json"]
        )

        def has_pin(state):
            board = self.documents.read(
                self.design.slug + "/board.json", state["documents"]["board.json"]
            ).json
            return any(
                c["refdes"] == refdes
                and any(p["name"] == pin for p in c.get("pins", []))
                for c in board["batch"]["components"]
            )

        try:
            for change in design_ops._heads(self.documents, head):
                h = change.json
                if h["op"] == "pin_remove" and h["previous"] is not None:
                    prior = self.documents.read(head.name, h["previous"]).json
                    if has_pin(prior) and not has_pin(h):
                        return True
        except DocumentMissing:
            # An imported head can predate the versions retained by this host.
            pass
        return False

    def pcb_pin_topology(self, ref_id, net, a, b, side):
        if not any(n["name"] == net for n in self.design.board["nets"]):
            return False
        if self.design.routes is None:
            self.design.routes = {
                "for": self.before,
                "copper": [],
                "planes": [],
                "routes": {},
            }
        row = self.design.routes["routes"].setdefault(
            net,
            {
                "tree": [],
                "topology": [],
                "layer_assign": [],
                "status": "unrouted",
                "fail": None,
                "meta": {},
            },
        )
        row["topology"] = pin_topology(row.get("topology") or [], a, b, side)
        return True

    def add_features(self, features):
        apply_features(self.design.board, features, Counter())

    def pcb_features_retire(self, ref_id, numbers, *, conn=None):
        features = self.design.board.get("features", [])
        features[:] = [f for i, f in enumerate(features, 1) if i not in numbers]

    def pcb_set_stackup(self, board_id, stackup, *, preset, sides):
        from precis_pcb import DEFAULT_STACKUP

        board = self.design.board
        meta = board.setdefault("meta", {})
        if stackup != DEFAULT_STACKUP:
            meta["stackup_layers"] = stackup
        else:
            meta.pop("stackup_layers", None)
        if not meta:
            board.pop("meta")
        values = dict(self.design.board_meta or {})
        if preset:
            values["stackup_preset"] = preset
        else:
            values.pop("stackup_preset", None)
        if sides:
            values["placement_sides"] = sides
        self.design.board_meta = values or None

    def pcb_move_instance(self, ref_id, refdes, **changes):
        moved = super().pcb_move_instance(ref_id, refdes, **changes)
        self.carry_routes()
        return moved

    def pcb_bind_part(self, ref_id, refdes, lcsc, *, label, value, conn):
        component = next(
            (p for p in self.design.board["components"] if p["refdes"] == refdes), None
        )
        if component is None:
            return None
        previous = component.get("part")
        part = self.catalog.part(lcsc)
        fp = self.catalog.footprint(lcsc) or {}
        resolved = {
            "footprint": part.get("package"),
            "height_mm": part.get("height_mm"),
            "courtyard": fp.get("courtyard"),
        }
        stamp = {k: v for k, v in resolved.items() if v is not None}
        stored_label = component.get("label") or refdes
        old_value = (component.get("part_meta") or {}).get("value")
        new_value, new_label, warning = part_label(
            refdes,
            lcsc,
            label,
            value,
            stored_label,
            str(old_value) if old_value is not None else "",
            part.get("params") or {},
        )
        component.update(
            {k: v for k, v in stamp.items() if k != "courtyard"},
            part=lcsc,
            label=new_label or stored_label,
        )
        if new_value is not None:
            component.setdefault("part_meta", {})["value"] = new_value
        self._catalog_documents()
        self.carry_routes()
        return {
            "previous_lcsc": previous,
            "stamp": stamp,
            "label": component["label"],
            "value": new_value,
            "label_warn": warning,
        }

    def pcb_merge_board_meta(self, ref_id, patch):
        self.design.order = {"jlc_order": patch["jlc_order"]}

    def fork_edges(self):
        return [
            edge
            for edge in self.links_for(self.ref_id, direction="out")
            if edge.src_chunk_id is None
        ]

    def fork_counts(self, edges):
        design = self.design
        batch = self._batch()
        parts = batch["components"]
        routes = design.routes or {}
        return {
            "pcb_boards": 1,
            "pcb_components": len(parts),
            "pcb_pins": sum(len(c.get("pins", [])) for c in parts),
            "pcb_features": len(self.pcb_features_list(self.ref_id)),
            "pcb_instances": len(parts),
            "pcb_nets": len(batch["nets"]),
            "pcb_netconns": len(batch["connections"]),
            "pcb_net_classes": len(batch.get("net_classes", {})),
            "pcb_local_footprints": len(batch.get("footprints", [])),
            "pcb_generators": len(design.board.get("generators", [])),
            "pcb_measures": len(self.pcb_measures_list(self.ref_id)),
            "pcb_roles": len(batch.get("roles", [])),
            "pcb_notes": len(design.notes),
            "pcb_routes": len(routes.get("routes", {})),
            "pcb_planes": len(self._all_planes()),
            "pcb_netlist_snapshots": len(design.snapshots),
            "pcb_fixed_copper": len(design.fixed_copper),
            "pcb_copper": len(routes.get("copper", [])),
            "pcb_drc_runs": len(design.checks),
            "pcb_drc_findings": sum(len(c["findings"]) for c in design.checks),
            "links": len(edges),
        }

    def fork(self, slug, title, edges, tx):
        from datetime import UTC, datetime

        from precis_pcb.design_files import write_design

        design = self.design  # private source snapshot, published under the new slug
        source = design.slug
        design.slug, design.title = slug, title
        design.board.setdefault("meta", {})["forked_from"] = {
            "slug": source,
            "ref_id": self.ref_id,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        design.stored = design.head = None
        design.log = []
        if design.footprints is not None:
            design.footprints["board"] = slug
        self.carry_routes()
        for check in design.checks:
            check.update({"for": None, "routes": None})
        docs = self.host.documents(tx=tx)
        write_design(docs, design, expect=None, op="fork")
        number = docs.thing(slug)
        for edge in edges:
            self.records.add_link(
                src_ref_id=number,
                dst_ref_id=edge.dst_ref_id,
                dst_pos=edge.dst_ord,
                relation=edge.relation,
                set_by=edge.set_by,
                meta=edge.meta,
                conn=tx,
            )
        self.records.add_link(
            src_ref_id=number,
            dst_ref_id=self.ref_id,
            relation="derived-from",
            set_by="system",
            meta={"op": "fork"},
            conn=tx,
        )
        return number
