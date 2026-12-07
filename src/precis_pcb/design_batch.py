"""Create or extend the exported batch of one privately loaded design."""

from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

from mcp_dispatch_store import canonical_json

from precis.errors import BadInput
from precis.utils.callform import render_verb
from precis.utils.link_tag_ops import apply_tag_ops
from precis.vendor import datasheets
from precis_pcb import (
    PRESET_SIDES,
    STACKUP_PRESETS,
    design_ops,
    local,
    planes,
    rows,
    run_record,
    stackup_preset,
)
from precis_pcb import catalog as pcb_catalog
from precis_pcb import generators as pcb_generators
from precis_pcb import ir as pcb_ir
from precis_pcb import padplace as pcb_padplace
from precis_pcb import silk as pcb_silk
from precis_pcb.board_script import _deauth_pad
from precis_pcb.capabilities import capability_for, validate_class_voltage
from precis_pcb.design_files import (
    Design,
    content_hash,
    design_revision,
    load_design,
    split_batch,
    write_design,
)
from precis_pcb.design_reader import EditReader, RecordsRequired


def _pcb_environment_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    """Validate batch declarations before any reference or board is written."""
    patch: dict[str, Any] = {}
    for key, vocabulary in (
        (
            "coating",
            ("none", "parylene", "conformal-acrylic", "conformal-silicone", "potting"),
        ),
        ("environment", ("indoor", "outdoor", "wet", "submerged")),
    ):
        if meta is not None and key in meta:
            value = meta[key]
            if not isinstance(value, str) or value not in vocabulary:
                raise BadInput(
                    f"meta.{key} {value!r} is not supported",
                    next=(
                        render_verb(
                            "put",
                            "pcb",
                            id="<id>",
                            args={"meta": {key: vocabulary[0]}},
                        )
                        + f"; {key} takes one of: "
                        + ", ".join(vocabulary)
                    ),
                )
            patch[key] = value
    if meta is not None and "enclosure" in meta:
        enclosure = meta["enclosure"]
        if not isinstance(enclosure, bool) and not (
            isinstance(enclosure, str)
            and enclosure.strip()
            and len(enclosure) <= 120
            and "\n" not in enclosure
            and "\r" not in enclosure
        ):
            raise BadInput(
                f"meta.enclosure {enclosure!r} is not a bool or short string",
                next='create {"path": "pcb/put", "id": "<id>", "args_meta": {"enclosure": false}}; '
                "enclosure takes True, False, or a nonblank single-line string "
                "of at most 120 characters",
            )
        patch["enclosure"] = enclosure
    return patch


def _check_written_facts(c: dict[str, Any], refdes: str) -> None:
    """Refuse a component row whose ``fixed_side``, ``group_fixed``,
    ``label_spot`` or ``pad_overrides`` is not what ``op='move'`` and
    ``op='pad'`` would have written. A batch carries them for a new part
    (the batch of a stored design does), and the operations judge them when
    they write: a put judges them here, by their shape."""
    for key in ("fixed_side", "group_fixed"):
        if c.get(key) is not None and not isinstance(c[key], bool):
            raise BadInput(
                f"pcb component {refdes!r}: {key!r} is a boolean flag "
                f"(true/false), got {c[key]!r}",
                next=f"{key}: true|false (JSON bool, not a string)",
            )
    spot = c.get("label_spot")
    if spot is not None and spot not in pcb_silk.LABEL_SPOT_ORDER:
        raise BadInput(
            f"pcb component {refdes!r}: label_spot must be one of "
            f"{', '.join(pcb_silk.LABEL_SPOT_ORDER)} (got {spot!r})",
            options=list(pcb_silk.LABEL_SPOT_ORDER),
        )
    if c.get("pad_overrides") is not None:
        problem = pcb_padplace.pad_overrides_problem(c["pad_overrides"])
        if problem:
            raise BadInput(
                f"pcb component {refdes!r}: pad_overrides {problem}",
                next="pad_overrides is the map op='pad' writes: {pad number: "
                "{dx, dy, w, h, drill} | {remove: true} | {add: {pad}}}, and "
                "'#holes': {add: [{x, y, dia_mm}], remove: [hole number]}",
            )


def _resolve_stackup(meta, preset, layers):
    preset_name: str | None = None
    sides: str | None = None
    if preset is not None:
        preset_name = str(preset).strip()
        if preset_name not in STACKUP_PRESETS:
            raise BadInput(
                f"meta.stackup_preset {preset_name!r} is not a stackup preset",
                next="meta.stackup_preset takes one of "
                + ", ".join(sorted(STACKUP_PRESETS)),
            )
        resolved = stackup_preset(preset_name)
        if isinstance(layers, list) and len(layers) != len(resolved):
            raise BadInput(
                f"meta.stackup_preset {preset_name!r} expands to "
                f"{len(resolved)} layers but meta.stackup_layers lists "
                f"{len(layers)} — the two keys disagree",
                next="drop one of the keys, or pick a preset whose "
                "count matches: " + ", ".join(sorted(STACKUP_PRESETS)),
            )
        sides = str(
            meta.get("placement_sides") or PRESET_SIDES.get(preset_name) or "both"
        )
    else:
        if not isinstance(layers, list):
            raise BadInput(
                "meta.stackup_layers must be a list of layer entries "
                f"(names or stackup dicts), got {type(layers).__name__}",
                next="meta.stackup_layers lists copper layers top→bottom "
                f"(outer pair {list(pcb_ir.OUTER_LAYER_NAMES)}), or use "
                "meta.stackup_preset with one of " + ", ".join(sorted(STACKUP_PRESETS)),
            )
        resolved = [
            entry
            if isinstance(entry, dict)
            else {
                "name": str(entry),
                "role": "signal",
                **(
                    {"routable": True}
                    if str(entry) not in pcb_ir.OUTER_LAYER_NAMES
                    else {}
                ),
            }
            for entry in layers
        ]
        # No preset to name a sides default — an authored
        # placement_sides still reaches the board meta (gr515869).
        authored_sides = meta.get("placement_sides")
        if authored_sides is not None:
            sides = str(authored_sides)
    try:
        stackup = pcb_ir.validate_stackup(resolved)
    except ValueError as exc:
        raise BadInput(
            str(exc),
            next="meta.stackup_layers lists copper layers top→bottom "
            f"(outer pair {list(pcb_ir.OUTER_LAYER_NAMES)}), or use "
            "meta.stackup_preset with one of " + ", ".join(sorted(STACKUP_PRESETS)),
        ) from exc
    return stackup, preset_name, sides


_FIXED_COPPER_FAB_PROCESS = "4layer"
#: envelope key -> :class:`precis_pcb.capabilities.CapabilityRow.jlc_min`
#: key. These, plus ``layers`` (from ``pcb_boards.stackup``, checked
#: separately), are the ONLY facts genuinely "on the board" today: the
#: board carries no authored clearance/track/via-size rule row anywhere in
#: the schema, so the gate compares against the same fixed capability
#: floor every generator already reads
#: (:func:`precis_pcb.generators.resolve_ewod_sizing`) rather than
#: inventing a second, unauthored source of truth. A row's envelope may
#: omit any of these — an omitted field is never checked.
_FIXED_COPPER_ENVELOPE_FIELDS = {
    "min_clearance_mm": "trace_spacing_mm",
    "min_track_mm": "trace_width_mm",
    "via_drill_mm": "drill_mm",
    "via_diameter_mm": "via_diameter_mm",
}


def _copper_envelope(layers):
    cap = capability_for(_FIXED_COPPER_FAB_PROCESS)
    out: dict[str, float | int | None] = {"layers": layers}
    for env_key, cap_key in _FIXED_COPPER_ENVELOPE_FIELDS.items():
        out[env_key] = cap.jlc_min.get(cap_key)
    return out


def _envelope_mismatch(envelope, current):
    if "layers" in envelope:
        want = envelope["layers"]
        have = current["layers"]  # always an int -- len(stackup)
        assert have is not None
        if int(want) != int(have):
            return (
                f"fixed copper envelope mismatch: fabric solved for "
                f"{want} layers, board has {have}"
            )
    for env_key in _FIXED_COPPER_ENVELOPE_FIELDS:
        if env_key not in envelope:
            continue
        want = envelope[env_key]
        have = current.get(env_key)
        if have is None or not math.isclose(
            float(want), float(have), rel_tol=1e-6, abs_tol=1e-6
        ):
            return (
                f"fixed copper envelope mismatch: fabric solved for "
                f"{env_key}={want!r}, board's current floor is {have!r}"
            )
    return None


def _present(row, keys):
    return {k: row[k] for k in keys if row.get(k) is not None}


def _pin(p, rd, declared):
    tags, meta = rows.pin_tags_meta(p, rd, declared)
    result = {
        "name": str(p["name"]).strip(),
        **_present(p, ("pad", "description", "note")),
    }
    if tags:
        result["tags"] = tags
    if meta:
        result["meta"] = meta
    return result


def _component(c, rd, part, number):
    pins = c.get("pins") or []
    declared = {str(p.get("name") or "").strip() for p in pins}
    rows.validate_tuple_clients(pins, rd)
    inst = rows.instance_row(c, declared=declared or None)
    out = _present(
        inst,
        (
            "refdes",
            "label",
            "footprint",
            "height_mm",
            "fixed",
            "max_travel_mm",
            "fixed_side",
            "group_fixed",
            "supply",
            "label_spot",
            "pad_overrides",
            "polarized",
            "supplies",
            "pin_swap_groups",
            "pin_decls",
            "group",
            "group_offset",
            "pattern",
            "pattern_instance",
            "edge_mate",
        ),
    )
    if inst["roles"]:
        out["roles"] = inst["roles"]
    if c.get("part_meta"):
        out["part_meta"] = c["part_meta"]
    out.update(_present(c, ("note", "frame")))
    if number:
        out["part"] = number
        if part:
            for field, column in (("footprint", "package"), ("height_mm", "height_mm")):
                if field not in out and part.get(column) is not None:
                    out[field] = part[column]
    if out.get("height_mm") is not None:
        out["height_mm"] = float(out["height_mm"])
    if inst["x"] is not None:
        out.update(
            x=float(inst["x"]), y=inst["y"], rot=inst["rot"], layer=inst["layer"]
        )
        if out["y"] is not None:
            out["y"] = float(out["y"])
    by_name = {}
    for p in pins:
        name = str(p.get("name") or "").strip()
        if name:
            by_name.setdefault(name, _pin(p, rd, declared))
    out["pins"] = list(by_name.values())
    return out


_NET_FIELDS = (
    ("class", ("net_class", "class")),
    ("current", ("est_current_a", "current")),
    ("width_mm", ("width_mm", "width")),
    ("note", ("note",)),
    ("working_voltage_v", ("working_voltage_v", "voltage")),
    ("impedance", ("impedance_ohm", "impedance")),
    ("edge_rate", ("edge_rate_v_per_ns", "edge_rate")),
    ("function", ("function_hint", "function")),
)


def _nets(batch, incoming, counts):
    nets = {n["name"]: n for n in batch["nets"]}
    for n in incoming:
        name = str(n.get("name") or "").strip()
        if not name:
            raise ValueError("pcb net needs a name (meaningful)")
        patch = {}
        for key, aliases in _NET_FIELDS:
            if name not in nets and key in ("class", "width_mm"):
                value = n.get(aliases[0]) or n.get(aliases[1])
            else:
                value = rows.first_present(n, *aliases)
            if value is not None:
                patch[key] = (
                    value if key in ("class", "function", "note") else float(value)
                )
        meta = {**(n.get("meta") or {}), **_present(n, ("frame",))}
        if n.get("rail") is not None:
            meta["rail"] = str(n["rail"]).strip()
        if meta:
            patch["meta"] = {**nets.get(name, {}).get("meta", {}), **meta}
        if name in nets:
            counts["nets_patched"] += bool(patch)
        else:
            counts["nets"] += 1
            nets[name] = {"name": name, "domain": "electrical"}
        nets[name].update(patch)
    return nets


def _memberships(wires):
    members = defaultdict(set)
    for endpoint, wire in wires.items():
        members[wire["net"]].add(endpoint)
    return members


def _check_free_ends(before, after, parts):
    free = {
        (rd, str(pin))
        for rd, part in parts.items()
        for supply in part.get("supplies") or []
        for block in supply.get("blocks") or []
        for pin in block
    }
    for net, members in after.items():
        if members != before.get(net) and len(members) >= 2 and members <= free:
            listed = ", ".join(f"{r}.{p}" for r, p in sorted(members))
            raise BadInput(
                f"pcb net {net!r} ({listed}) has only supply pins, "
                "which are free ends: a net is named after its constrained "
                "end, so connect a constrained terminal (e.g. the client "
                "electrode) or tag the clients `client_of` and let the "
                "matcher bind them"
            )


def _measure(raw):
    m = rows.measure_row(raw)
    metric = str(m.get("metric") or "").strip()
    if not metric:
        raise ValueError("pcb measure needs a metric")
    entry = dict(
        metric=metric,
        strength=m.get("strength") or "gauge",
        meta=dict(m.get("meta") or {}),
        operands=list(m.get("operands") or []),
        **_present(m, ("goal", "weight", "reason", "direction")),
    )
    for key in ("weight", "goal"):
        if key in entry:
            entry[key] = float(entry[key])
    return entry


def _feature(f):
    kind = str(f.get("ftype") or f.get("type") or "").strip()
    if not kind:
        raise ValueError("pcb feature needs an ftype")
    entry = dict(
        ftype=kind,
        rot=rows.rot_deg(f),
        **_present(f, ("x", "y", "layer", "fixed", "geom", "note")),
    )
    for axis in ("x", "y"):
        if axis in entry:
            entry[axis] = float(entry[axis])
    if f.get("layers"):
        entry["geom"] = {**(entry.get("geom") or {}), "layers": list(f["layers"])}
    if f.get("reason"):
        entry["geom"] = {**(entry.get("geom") or {}), "reason": str(f["reason"])}
    return entry


def apply_features(batch, features, counts):
    for f in features:
        if planes.is_plane_net_feature(f):
            continue
        feature = _feature(f)
        kept = batch.setdefault("features", [])
        if feature["ftype"] == "outline":
            old = [f for f in kept if f["ftype"] == "outline"]
            counts["outline_replaced"] += len(old)
            kept[:] = [f for f in kept if f not in old]
        kept.append(feature)
        counts["features"] += 1


def check_stackup_planes(stackup, existing, known, preset_name, slug):
    declared = {e["name"]: e["plane_net"] for e in stackup if "plane_net" in e}
    # `pour_nets` declares the same thing for a fill-carried net on a
    # signal layer (gr486958): exactly one named net -> the same
    # pcb_planes write. A layer listing several is recorded only —
    # one sheet cannot pour two nets.
    for e in stackup:
        pour_nets = e.get("pour_nets") or []
        if e["name"] not in declared and len(pour_nets) == 1:
            declared[str(e["name"])] = str(pour_nets[0])
    clashes = [
        f"{layer} already pours {existing[layer]!r}"
        for layer, net in declared.items()
        if layer in existing and existing[layer] != net
    ]
    if clashes:
        raise BadInput(
            "stackup: " + "; ".join(clashes) + " — a layer is one sheet "
            "of copper, so drop the plane_net here or reassign the layer",
            next=(
                'create {"path": "pcb/put", "op": "plane_net", '
                '"layer": "In1.Cu", "net": "GND"}'
            ),
        )
    # CHECKED before any of it is WRITTEN. `pcb_assign_plane` returns 0
    # for a net that does not resolve, so assigning-and-checking in one
    # pass would leave the first declaration written and the second
    # rejected — the board keeping half of an instruction this call
    # then reports as an error, with the stackup itself never stored.
    missing = [
        f"{layer}: no net {net!r}"
        for layer, net in declared.items()
        if net not in known
    ]
    # A `fill` is resolved at route time from the stackup (never mirrored
    # into pcb_planes, so dropping the key turns the fill off), but a
    # fill naming no net is the same author error as a plane_net.
    missing += [
        f"{e['name']}: fill names no net {e['fill']!r}"
        for e in stackup
        if e.get("fill") and str(e["fill"]) not in known
    ]
    if missing:
        raise BadInput(
            "stackup: " + "; ".join(missing) + " — author the nets before "
            "declaring a plane_net or fill for them, or omit the key"
            + (
                "; a preset's ground net is renamed with ground=" if preset_name else ""
            ),
            next=(
                render_verb(
                    "put",
                    "pcb",
                    op="stackup",
                    preset=str(preset_name),
                    ground="<your ground net>",
                )
                if preset_name
                else f"{render_verb('get', 'pcb', id=str(slug))}"
            ),
        )
    return declared


def _json_same(a: Any, b: Any) -> bool:
    """Structural equality tolerant of the jsonb round-trip — numbers
    compare by value (an authored ``10`` reads back ``10.0``), dicts and
    lists recursively. :meth:`PcbMixin._pcb_reput_existing` uses it to tell
    "authored the same value the row already holds" (idempotent, not
    ignored) from "authored a change that was dropped" (gr520369)."""
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-9)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_json_same(x, y) for x, y in zip(a, b))
    return a == b


#: A re-put's ``i.meta`` placement-constraint keys, diffed against the
#: stored instance meta (:meth:`_pcb_reput_ignored_fields`).
_REPUT_INSTANCE_META_KEYS = (
    "group",
    "group_offset",
    "pattern",
    "pattern_instance",
    "edge_mate",
    "pad_overrides",
    "label_spot",
)

#: A re-put's ``c.meta`` component-fact keys, diffed against the
#: stored component meta. ``part_meta`` is handled separately — it
#: stores under ``meta['part']``, not its own key. ``polarized`` is
#: absent on purpose: component metadata a re-put PATCHES
#: (:meth:`_pcb_reput_existing`), never an ignored field.
_REPUT_COMPONENT_META_KEYS = (
    "pin_swap_groups",
    "pin_decls",
    "supplies",
)


def _ignored_fields(c, refdes, stored, pins):
    fields: list[str] = []

    def changed(key: str, stored: Any) -> None:
        authored = c.get(key)
        if authored is not None and not _json_same(authored, stored):
            fields.append(key)

    changed("x", stored.get("x"))
    changed("y", stored.get("y"))
    if c.get("rot") is not None or c.get("rot_deg") is not None:
        try:
            authored_rot = rows.rot_deg(c)
        except (TypeError, ValueError):
            authored_rot = None
        if authored_rot is not None and (
            stored.get("rot") is None
            or not math.isclose(
                float(authored_rot), float(stored.get("rot")), rel_tol=0.0, abs_tol=1e-9
            )
        ):
            fields.append("rot")
    changed("layer", stored.get("layer"))
    changed("fixed", stored.get("fixed"))
    if c.get("roles") is not None and sorted(map(str, c["roles"] or [])) != sorted(
        map(str, stored.get("roles") or [])
    ):
        fields.append("roles")
    for k in _REPUT_INSTANCE_META_KEYS:
        changed(k, stored.get(k))
    changed("max_travel_mm", stored.get("max_travel_mm"))
    changed("fixed_side", bool(stored.get("fixed_side")))
    changed("group_fixed", bool(stored.get("group_fixed")))
    # An authored label '' stores as the refdes
    # (`_pcb_insert_component`'s `label or refdes`), so diff the
    # EFFECTIVE value — a re-put authoring `label: ''` on the part it
    # names is idempotent, not a change.
    authored_label = c.get("label")
    if authored_label is not None and not _json_same(
        str(authored_label or refdes), stored.get("label")
    ):
        fields.append("label")
    part = c.get("part_lcsc") or c.get("part")
    if (
        part is not None
        and str(part).strip().upper() != str(stored.get("part") or "").strip().upper()
    ):
        fields.append("part")
    changed("footprint", stored.get("footprint"))
    changed("courtyard", stored.get("courtyard"))
    changed("centroid", stored.get("centroid"))
    changed("height_mm", stored.get("height_mm"))
    changed("note", stored.get("note"))
    # ``value`` lives at ``meta.part.value`` (the stamped value;
    # op='part' rewrites it, gr553735) — diffed against the stored
    # blob the same presence-based way.
    changed("value", (stored.get("part_meta") or {}).get("value"))
    for k in _REPUT_COMPONENT_META_KEYS:
        changed(k, stored.get(k))
    changed("part_meta", stored.get("part_meta"))

    if c.get("pins"):
        declared = set(pins) | {
            str(p.get("name") or "").strip() for p in c["pins"] if isinstance(p, dict)
        }
        new_name = False
        dropped = False
        prose = False
        pad_diff = False
        for p in c["pins"]:
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or "").strip()
            if not name:
                continue
            stored_pin = pins.get(name)
            if stored_pin is None:
                # A name the component still lacks after this batch's
                # own connections had their chance to mint it: the
                # declaration was dropped outright, and op='pins'
                # refuses unknown names — reported separately so the
                # reply can name the step that DOES create it.
                new_name = True
                continue
            st_tags, st_meta, st_desc, st_note, st_pad = stored_pin
            # An authored pad that disagrees with the stored binding
            # is dropped like every other pin field — a pin's pad is
            # written once at insert and NO op revisits it (op='pins'
            # refuses 'pad'; a connection mints the pin padless, so
            # any authored pad on this batch's own minted pin reads as
            # a difference here). Batch-internal pad conflicts are
            # refused by validate_pin_declarations before this point.
            if (
                p.get("pad") is not None
                and str(p["pad"]).strip() != str(st_pad or "").strip()
            ):
                pad_diff = True
            # A bare {name, pad} re-declaration wires connections; it
            # asserts no semantics, so it is not a dropped change.
            if set(p) - {"name", "pad"}:
                try:
                    tags, meta = rows.pin_tags_meta(p, refdes, declared)
                except ValueError:
                    dropped = True
                    break
                if sorted(map(str, tags)) != sorted(
                    map(str, st_tags)
                ) or not _json_same(meta, st_meta):
                    dropped = True
                if (
                    p.get("description") is not None
                    and not _json_same(p.get("description"), st_desc)
                ) or (
                    p.get("note") is not None and not _json_same(p.get("note"), st_note)
                ):
                    prose = True
        if dropped:
            fields.append("pins")
        if prose:
            fields.append("pins (description/note)")
        if new_name:
            fields.append("pins (new name)")
        if pad_diff:
            fields.append("pins (pad)")
    return fields


def _jsonb_order(value):
    if isinstance(value, dict):
        return {
            k: _jsonb_order(value[k])
            for k in sorted(value, key=lambda k: (len(k.encode()), k))
        }
    if isinstance(value, list):
        return [_jsonb_order(v) for v in value]
    return value


class BatchEdit(EditReader):
    """Apply a batch to a private design and let the existing handler judge it.

    Only publish() writes the documents, expecting the revisions seen on open().
    Catalogue reads, host records and jobs keep their own identities.
    """

    @classmethod
    def open(cls, host, records, slug):
        documents = host.documents()
        existing = documents.revision(f"{slug}/design.json") is not None
        design = (
            load_design(documents, slug)
            if existing
            else Design(slug, slug, {"components": [], "nets": [], "connections": []})
        )
        return cls.bind(
            host,
            records,
            documents,
            design,
            documents.thing(slug) if existing else 0,
            existing,
        )

    @classmethod
    def bind(cls, host, records, documents, design, ref_id, existing):
        # The private judge needs an identity before the first publication.
        # Only the number obtained after publication can address host records.
        reader = cls(
            design,
            ref_id,
            host.catalog,
            records,
            documents,
        )
        reader.host = host
        reader.before = design.revision() if existing else None
        reader.original_title = design.title
        reader.had_parts = bool(reader._numbers())
        reader.exists = existing
        reader.keep_routes = (
            design.routes is not None and design.routes["for"] == reader.before
        )
        return reader

    def pcb_fixed_copper_list(self, board_id):
        return sorted(
            super().pcb_fixed_copper_list(board_id),
            key=lambda row: row.get("fixed_id", 0),
        )

    def pcb_routes_get(self, ref_id):
        # The placement digest includes the topology for every live net.
        stored = super().pcb_routes_get(ref_id)
        return {
            n["name"]: stored.get(
                n["name"],
                {
                    "tree": [],
                    "topology": [],
                    "layer_assign": [],
                    "status": "unrouted",
                    "fail": None,
                    "meta": {},
                },
            )
            for n in self.design.board["nets"]
        }

    def pcb_load(self, ref_id):
        graph = super().pcb_load(ref_id)
        graph["net_classes"] = {
            name: _jsonb_order(rule)
            for name, rule in sorted(graph["net_classes"].items())
        }
        return graph

    def get_ref(self, *, kind, id):
        if kind == "pcb" and not self.exists:
            return None
        return super().get_ref(kind=kind, id=id)

    def publish(self, tags, untags):
        if tags or untags:
            self._records("add_tag" if tags else "remove_tag")
        numbers = self._numbers()
        reconcile = self.had_parts or bool(numbers)
        if reconcile:
            self._records("links_for")
        records_tx = self.records.tx() if tags or untags or reconcile else nullcontext()
        counts = None
        with records_tx as tx, ExitStack() as bindings:
            if tx is not None:
                # The importer reads the board and may publish pours after
                # this transaction closes. Keep the unbound document handle.
                bindings.callback(setattr, self, "documents", self.documents)
                self.documents = self.host.documents(tx=tx)
            self.carry_routes()
            self._carry_title_checks()
            if self.before is None:
                write_design(self.documents, self.design, expect=None, op="put")
                self._loaded_content = self._content_hash()
            else:
                self.commit(self.before, "put")
            self.ref_id = self.documents.thing(self.design.slug)
            if reconcile:
                self._part_links(numbers, tx)
            if tags or untags:
                counts = apply_tag_ops(
                    self.records, "pcb", self.ref_id, tags=tags, untags=untags, conn=tx
                )
        return self.get_ref(kind="pcb", id=self.ref_id), counts

    def _carry_title_checks(self):
        # The table check stamps cover geometry and copper. A title edit
        # changes the document hashes without changing either check input.
        design = self.design
        if not design.checks or self.original_title == design.title:
            return
        board = {**design.board_document(), "title": self.original_title}
        if (
            design_revision(board, design.placement_document(), design.trace)
            != self.before
        ):
            return
        routes = design.routes_document()
        prior = content_hash({**routes, "for": self.before}) if routes else None
        for check in design.checks:
            if check["for"] == self.before and check["routes"] == prior:
                check["for"] = design.revision()
                check["routes"] = content_hash(routes) if routes else None

    def _part_links(self, numbers, tx):
        placed = defaultdict(list)
        for part in self.design.board["components"]:
            if part.get("part"):
                placed[part["part"].strip().upper()].append(part["refdes"])
        links = self.links_for(self.ref_id, direction="out", relation="contains")
        targets = self.fetch_refs_by_ids({edge.dst_ref_id for edge in links})
        current = {
            edge.dst_ref_id: edge.meta or {}
            for edge in links
            if targets.get(edge.dst_ref_id)
            and targets[edge.dst_ref_id].kind == "part"
            and edge.src_chunk_id is None
            and edge.dst_chunk_id is None
        }
        for number in numbers:
            pid = self.catalog.record(number)
            if pid is None and pcb_catalog.part(number) is not None:
                pid = self._records("ensure_part_ref")(
                    number, set_by="system", conn=tx, uncatalogued_ok=True
                )
            if pid is None:
                continue
            edge = {"refdes": sorted(placed[number]), "qty": len(placed[number])}
            prior = current.pop(pid, {})
            if any(prior.get(k) != v for k, v in edge.items()):
                self._records("add_link")(
                    src_ref_id=self.ref_id,
                    dst_ref_id=pid,
                    relation="contains",
                    set_by="system",
                    meta=edge,
                    merge_meta=True,
                    conn=tx,
                )
        for pid in current:
            self._records("remove_link")(
                src_ref_id=self.ref_id, dst_ref_id=pid, relation="contains", conn=tx
            )

    def previous_placement(self, digest, idem_key, graph):
        # The queue's worker text and a prior terminal outcome both belong to the host.
        self._records("recent_heartbeats")
        if self.before is None:
            return None
        jobs = sorted(
            self._jobs(parent_id=self.ref_id), key=lambda j: j.id, reverse=True
        )
        for job in jobs:
            meta = job.meta or {}
            record = meta.get("run_record")
            if not isinstance(record, dict):
                continue
            on_input = meta.get("idem_key") == idem_key
            if not on_input and record.get("result_digest") != digest:
                continue
            if self._terminal(job):
                matched = "input" if on_input else "result"
                valid = run_record._validate(
                    job.id,
                    record,
                    "place",
                    matched,
                    run_record.footprint_fingerprint(graph),
                )
                if valid is not None:
                    return run_record.RunHit(job.id, valid, matched)
        return None

    def _jobs(self, **filters):
        offset = 0
        while True:
            page = self._records("recent_refs")(
                ["job"], limit=256, offset=offset, **filters
            )
            yield from page
            if len(page) < 256:
                return
            offset += len(page)

    def _terminal(self, job):
        return any(
            t.prefix == "STATUS" and t.value in run_record._TERMINAL
            for t in self.tags_for(job.id)
        )

    def claiming_worker_live(self, minutes):
        since = datetime.now(UTC) - timedelta(minutes=minutes)
        return any(
            h.ts > since and (h.meta or {}).get("boot_ids")
            for h in self._records("recent_heartbeats")()
        )

    def tx(self):
        # A replay writes its poses and copper into this private batch.
        return nullcontext()

    def pcb_set_pose(self, ref_id, poses, *, meta=None, conn):
        present = {c["refdes"] for c in self.design.board["components"]}
        for rd in poses.keys() & present:
            x, y, rot = poses[rd]
            lock = self.design.poses.get(rd, {}).get("fixed")
            changes = {} if lock in ("both", "xy") else {"x": x, "y": y}
            if lock not in ("both", "rot"):
                changes["rot"] = rot
            self.pcb_move_instance(ref_id, rd, conn=conn, **changes)
        if meta is not None:
            self.design.last_place = meta["last_place"]
        return len(poses.keys() & present)

    def pcb_fixed_copper_retire_ids(self, board_id, numbers, *, conn):
        old = self.design.fixed_copper
        self.design.fixed_copper = [r for r in old if r.get("fixed_id") not in numbers]
        return len(old) - len(self.design.fixed_copper)

    def queue_datasheets(self, *, force, numbers=None, parent_id=None):
        if numbers is None:
            numbers = self._numbers()
        if parent_id is None:
            parent_id = self.ref_id
        if numbers:
            self._records("recent_refs")
        pending = set()
        pulls = facts = 0
        try:
            states = self.part_datasheet_states(numbers)
            for number, state in states.items():
                if datasheets._needs_pull(state, force):
                    q = self.host.jobs.queue(
                        job_type=datasheets.JOB_TYPE,
                        executor="job_inproc",
                        parent_id=parent_id,
                        params={"lcsc": number},
                        idem_key=datasheets.idem_key(number),
                    )
                    pulls += not q.reused
                    pending.add(number)
        except RecordsRequired:
            raise
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not queue datasheet pulls for %s", self.ref_id, exc_info=True
            )
        try:
            states = self.part_datasheet_states(numbers)
            if not states:
                return pulls, facts
            since = datetime.now(UTC) - timedelta(days=1)
            today = sum(
                1
                for deleted in (False, True)
                for j in self._jobs(deleted=deleted, updated_since=since)
                if j.created_at >= since
                and (j.meta or {}).get("job_type") == datasheets.FACTS_JOB_TYPE
            )
            other_pulls = None
            for number, state in states.items():
                if today + facts >= datasheets.FACTS_DAILY_LIMIT:
                    break
                if number not in pending and state["datasheet"] is None:
                    if other_pulls is None:
                        other_pulls = {
                            (job.meta["params"] or {}).get("lcsc")
                            for job in self._jobs()
                            if (job.meta or {}).get("job_type") == datasheets.JOB_TYPE
                            and isinstance(job.meta.get("params"), dict)
                            and not self._terminal(job)
                        }
                    pending.update(other_pulls)
                if number not in pending and state["datasheet"] is None:
                    continue
                pid = state["part_ref_id"]
                part = self.get_ref(kind="part", id=pid) if pid is not None else None
                if part and ((part.meta or {}).get("datasheet_facts") or {}).get(
                    "extracted_at"
                ):
                    continue
                q = self.host.jobs.queue(
                    job_type=datasheets.FACTS_JOB_TYPE,
                    executor="claude_inproc",
                    parent_id=parent_id,
                    params={"lcsc": number},
                    idem_key=datasheets.facts_idem_key(number),
                )
                facts += not q.reused
        except RecordsRequired:
            raise
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not queue datasheet facts for %s", self.ref_id, exc_info=True
            )
        return pulls, facts

    def pcb_apply(
        self,
        *,
        slug,
        title,
        components,
        nets,
        connections,
        measures,
        features,
        footprints,
        generators,
        meta,
        conn,
        seeded,
        mapped,
        ignored,
        applied,
    ):
        design = self.design
        created = not self.exists
        self.exists = True
        design.title = title
        batch = design.batch()
        for section in ("components", "nets", "connections"):
            batch.setdefault(section, [])
        counts = Counter()
        environment = _pcb_environment_meta(meta)
        if environment:
            design.board_meta = {**(design.board_meta or {}), **environment}
        stackup = None
        if meta:
            if meta.get("stackup_preset") is not None or meta.get("stackup_layers"):
                stackup, preset, sides = _resolve_stackup(
                    meta, meta.get("stackup_preset"), meta.get("stackup_layers")
                )
                if sides is not None:
                    design.board_meta = {
                        **(design.board_meta or {}),
                        "placement_sides": sides,
                    }
            elif meta.get("placement_sides") is not None:
                design.board_meta = {
                    **(design.board_meta or {}),
                    "placement_sides": str(meta["placement_sides"]),
                }
            authored = dict(meta)
            if "generated" in authored and isinstance(authored["generated"], dict):
                old_binding = (batch.get("meta", {}).get("generated") or {}).get(
                    "trace"
                )
                if old_binding != authored["generated"].get("trace"):
                    design.trace = None
            if "last_place" in authored:
                design.last_place = authored.pop("last_place")
            if "last_route" in authored:
                summary = authored.pop("last_route")
                routes = design.routes or {
                    "for": design.revision(),
                    "routes": {},
                    "copper": [],
                    "planes": [],
                }
                if summary is None:
                    routes.pop("last_route", None)
                else:
                    routes["last_route"] = summary
                design.routes = (
                    routes
                    if any(routes.get(k) for k in ("copper", "planes", "routes"))
                    or summary is not None
                    else None
                )
                self.keep_routes = design.routes is not None
            if authored:
                batch.setdefault("meta", {}).update(authored)
            if design.board_meta:
                design.board_meta = {
                    k: v
                    for k, v in design.board_meta.items()
                    if k not in batch.get("meta", {})
                    or canonical_json(batch["meta"][k]) != canonical_json(v)
                } or None

        added_copper = []
        for name, expansion in self._expansions(batch, generators, seeded):
            added_copper.extend(expansion.copper)
            components.extend(expansion.components)
            nets.extend(expansion.nets)
            connections.extend(expansion.connections)
            footprints.extend(expansion.footprints)
            output = design.generated[name]
            counts["generators"] += 1
            counts["measures"] += len(output["measures"])
            counts["features"] += len(output["features"])

        fps = {f["name"]: f for f in batch.get("footprints", [])}
        for f in footprints:
            name, data = rows.normalize_footprint(f)
            fp = {
                "name": name,
                "pads": [_deauth_pad(p) for p in data["pads"]],
                **_present(data, ("pin_map", "courtyard", "centroid", "note")),
            }
            fp.update({k: data[k] for k in ("holes", "graphics") if data.get(k)})
            fps[name] = fp
            counts["footprints"] += 1
        if fps:
            batch["footprints"] = [fps[k] for k in sorted(fps)]
        local_fps = local._local_footprints(batch)
        parts = {p["refdes"]: p for p in batch["components"]}
        decls = defaultdict(list)
        completion = {}
        reused = []
        for raw in components:
            c = dict(raw)
            rd = str(c.get("refdes") or "").strip()
            if not rd:
                raise ValueError("pcb component needs a refdes")
            # `lcsc` is the third key of a part number, as for `rows` and
            # `local.batch_to_graph`.
            for key in ("part", "part_lcsc", "lcsc"):
                if c.get(key) is not None and (canonical := rows.lcsc_id(c[key])):
                    c[key] = canonical
            number = c.get("part_lcsc") or c.get("part") or c.get("lcsc")
            stored = parts.get(rd, {})
            sources = {
                "footprint": c.get("footprint") or stored.get("footprint"),
                "part": number or stored.get("part"),
            }
            fp = self._resolved_fp(sources, local_fps)
            completion[rd] = sources
            decls[rd].extend(c.get("pins") or [])
            rows.validate_pin_declarations(decls[rd], rd, (fp or {}).get("pin_map"))
            if c.get("supplies") is not None:
                c["supplies"] = rows.normalize_supplies(
                    c["supplies"],
                    rd,
                    {str(p.get("name") or "").strip() for p in decls[rd]} or None,
                )
            if c.get("supply") is not None:
                try:
                    c["supply"] = rows.normalize_supply(c["supply"], rd)
                except ValueError as exc:
                    raise BadInput(
                        str(exc),
                        next="supply: {mode:'consign', mpn:'…', mfr?, vendor?, lead_time_days?, as_of?}",
                    ) from exc
            if c.get("polarized") is not None and not isinstance(c["polarized"], bool):
                raise BadInput(
                    f"pcb component {rd!r}: 'polarized' is a boolean flag (true/false), got {c['polarized']!r}",
                    next="polarized: true|false (JSON bool, not a string)",
                )
            _check_written_facts(c, rd)
            if rd in parts:
                reused.append(c)
            else:
                name = c.get("footprint")
                if name is not None and not number and name not in fps:
                    raise BadInput(
                        f"pcb component {rd!r}: footprint {name!r} names no footprint on this board — the part would get no pads",
                        next=f"author it in the same put — args={{'footprints': [{{'name': {name!r}, 'pads': [...]}}]}} — or, in a board script, register it with b.footprint(pcb.Footprint({name!r}, [...])) before b.part(); footprint rows are per-board — re-author one carried by another board under this put",
                    )
                parts[rd] = _component(
                    c,
                    rd,
                    pcb_catalog.part(str(number).strip().upper()) if number else None,
                    number,
                )
                counts["components"] += 1

        live = {
            rd: {p["name"] for p in c.setdefault("pins", [])} for rd, c in parts.items()
        }
        resolved = {
            rd: fp for rd, c in parts.items() if (fp := self._resolved_fp(c, local_fps))
        }
        for rd, sources in completion.items():
            sources["footprint"] = sources["footprint"] or parts[rd].get("footprint")
            labels = rows.footprint_pin_labels(self._resolved_fp(sources, local_fps))
            if live[rd] <= labels.keys():
                for name, pin in labels.items():
                    if name not in live[rd]:
                        parts[rd]["pins"].append(
                            {
                                "name": name,
                                **({"tags": pin["tags"]} if pin["tags"] else {}),
                                "meta": {"completed_from_footprint": True},
                            }
                        )
                        live[rd].add(name)
                        counts["pins_completed"] += 1
        net_rows = _nets(batch, nets, counts)
        declared_nets = set(net_rows)
        if added_copper:
            current = _copper_envelope(
                len(stackup if stackup is not None else local._stackup(batch))
            )
            for row in added_copper:
                mismatch = _envelope_mismatch(row.get("envelope") or {}, current)
                if mismatch:
                    raise ValueError(mismatch)
                if row.get("net") and row["net"] not in declared_nets:
                    raise ValueError(
                        f"pcb fixed copper row references unknown net {row['net']!r}"
                    )
        wires = {(k["refdes"], k["pin"]): k for k in batch["connections"]}
        before = _memberships(wires) if connections else {}
        connections, changes = rows.map_pad_numbers(connections, resolved, live)
        mapped.extend(changes)
        for k in connections:
            name, rd, pin = (
                str(k.get(key) or "").strip() for key in ("net", "refdes", "pin")
            )
            if not (name and rd and pin):
                raise ValueError("pcb connection needs net, refdes, and pin")
            if rd not in parts:
                raise ValueError(f"pcb connection references unknown refdes {rd!r}")
            net_rows.setdefault(name, {"name": name, "domain": "electrical"})
            if pin not in live[rd]:
                parts[rd]["pins"].append({"name": pin})
                live[rd].add(pin)
            wire = wires.setdefault(
                (rd, pin), {"refdes": rd, "pin": pin, **_present(k, ("note",))}
            )
            wire["net"] = name
            counts["conns"] += 1

        if connections:
            _check_free_ends(before, _memberships(wires), parts)
        batch["components"] = [parts[k] for k in sorted(parts)]
        batch["nets"] = [net_rows[k] for k in sorted(net_rows)]
        batch["connections"] = sorted(
            wires.values(), key=lambda k: (k["net"], k["refdes"], k["pin"])
        )
        for c in reused:
            self._reput(c, parts[c["refdes"].strip()], ignored, applied)
        for m in measures:
            measure = _measure(m)
            # Export drops unresolvable database feature numbers. Documents
            # address a feature operand by its point.
            if not any(
                isinstance(v, dict) and "feature_id" in v for v in measure["operands"]
            ):
                batch.setdefault("measures", []).append(measure)
            counts["measures"] += 1
        apply_features(batch, features, counts)
        design.board, design.poses = split_batch(batch)
        if stackup is not None:
            self._stackup_planes(stackup, preset, declared_nets)
        self._catalog_documents()
        counts["planes"] += self._planes(
            planes.plane_rows_from_features(features), "features: plane_net"
        )
        return self.get_ref(kind="pcb", id=slug), created, counts

    def _expansions(self, batch, calls, seeded):
        design = self.design
        recipes = {g["name"]: g for g in batch.get("generators", [])}
        next_fixed = 1 + max(
            (row.get("fixed_id", 0) for row in design.fixed_copper), default=0
        )
        for g in calls:
            name = str(g.get("name") or "").strip()
            if not name:
                raise ValueError("pcb generator needs a name")
            kind = str(g.get("generator") or "").strip()
            if not kind:
                raise ValueError(f"pcb generator {name!r} needs a 'generator' type")
            exp = pcb_generators.expand(kind, name, dict(g.get("params") or {}))
            recipe = {
                "name": name,
                "generator": exp.generator,
                "params": exp.canonical_params,
            }
            prev = (design.generated or {}).get(name)
            if (
                not g.get("regenerate")
                and recipes.get(name) == recipe
                and prev
                and prev["version"] == exp.version
            ):
                continue
            owned = {}
            if prev:
                owned = {
                    c["refdes"]: c
                    for c in batch["components"]
                    if c["refdes"] == prev["refdes"]
                    or c["refdes"].startswith(name + "_")
                }
                batch["components"] = [
                    c for c in batch["components"] if c["refdes"] not in owned
                ]
                batch["connections"] = [
                    c for c in batch["connections"] if c["refdes"] not in owned
                ]
                joined = {c["net"] for c in batch["connections"]}
                retired = {
                    n["name"]
                    for n in batch["nets"]
                    if n["name"].startswith(name + "_") and n["name"] not in joined
                }
                batch["nets"] = [n for n in batch["nets"] if n["name"] not in retired]
                if design.routes:
                    for net in retired:
                        design.routes["routes"].pop(net, None)
                    design.routes["copper"] = [
                        r
                        for r in design.routes["copper"]
                        if r.get("net") not in retired
                    ]
                design.fixed_copper = [
                    r for r in design.fixed_copper if r.get("generator_name") != name
                ]
            for c in exp.components:
                rd = c["refdes"]
                if rd in owned and not g.get("regenerate"):
                    for k in ("x", "y", "rot", "layer"):
                        c[k] = owned[rd].get(k)
                else:
                    seeded.append(rd)
            recipes[name] = recipe
            batch["generators"] = [recipes[k] for k in sorted(recipes)]
            if exp.net_classes:
                batch.setdefault("net_classes", {}).update(exp.net_classes)
            if design.generated is None:
                design.generated = {}
            design.generated[name] = {
                "refdes": exp.refdes,
                "version": exp.version,
                "ledger": exp.ledger,
                "features": [_feature(f) for f in exp.features],
                "measures": [_measure(m) for m in exp.measures],
            }
            next_fixed = self._append_fixed_copper(
                name, kind, exp.version, exp.copper, next_fixed
            )
            yield name, exp

    def _append_fixed_copper(self, name, kind, version, copper, next_fixed):
        for row in copper:
            ctype = str(row.get("ctype") or "").strip()
            if ctype not in ("track", "via"):
                raise ValueError(
                    f"pcb fixed copper row needs ctype 'track' or 'via', got {ctype!r}"
                )
            layer = str(row.get("layer") or "").strip()
            if not layer:
                raise ValueError("pcb fixed copper row needs a layer")
            if not row.get("geom"):
                raise ValueError("pcb fixed copper row needs geom")
            self.design.fixed_copper.append(
                {
                    "net": row.get("net"),
                    "layer": layer,
                    "ctype": ctype,
                    **row["geom"],
                    "fixed": True,
                    "generator_name": name,
                    "generator": kind,
                    "generator_version": str(version),
                    "meta": row.get("meta") or {},
                    "envelope": row.get("envelope") or {},
                    "fixed_id": next_fixed,
                }
            )
            next_fixed += 1
        self.design.fixed_copper.sort(key=canonical_json)
        return next_fixed

    def carry_routes(self):
        if self.keep_routes and self.design.routes is not None:
            self.design.routes["for"] = self.design.revision()

    def pcb_move_instance(self, ref_id, refdes, *, conn=None, **changes):
        return super().pcb_move_instance(ref_id, refdes, **changes)

    def unplace_seed(self, refdes):
        pose = self.design.poses.get(refdes, {})
        for key in ("x", "y", "rot", "layer"):
            pose.pop(key, None)
        if not pose:
            self.design.poses.pop(refdes, None)

    def _stackup_planes(self, stackup, preset_name, known):
        declared = self.pcb_check_stackup_planes(
            self.ref_id,
            self.ref_id,
            stackup,
            preset_name=preset_name,
            slug=self.design.slug,
            known=known,
        )
        self.pcb_apply_stackup_planes(self.ref_id, declared)

    def pcb_check_stackup_planes(
        self, ref_id, board_id, stackup, *, preset_name, slug, known=None
    ):
        existing = {
            r["layer"]: r["net"]
            for r in sorted(self._all_planes(), key=lambda r: (r["layer"], r["net"]))
        }
        if known is None:
            known = {n["name"] for n in self.design.board["nets"]}
        return check_stackup_planes(stackup, existing, known, preset_name, slug)

    def pcb_apply_stackup_planes(self, ref_id, declared):
        for layer, net in declared.items():
            design_ops.assign_plane(self.design, layer, net, None)

    def _resolved_fp(self, part, local_fps):
        fp = local_fps.get(part.get("footprint"))
        if fp is not None:
            return fp
        number = part.get("part") or part.get("part_lcsc")
        return (
            pcb_catalog.footprint(
                self.documents, str(rows.lcsc_id(number) or number).strip().upper()
            )
            if number
            else None
        )

    def _reput(self, c, stored, ignored, applied):
        rd = stored["refdes"]
        if c.get("polarized") is not None and c["polarized"] != stored.get("polarized"):
            stored["polarized"] = c["polarized"]
            applied.setdefault(rd, []).append("polarized")
        pins = {
            p["name"]: (
                p.get("tags", []),
                p.get("meta", {}),
                p.get("description"),
                p.get("note"),
                p.get("pad"),
            )
            for p in stored["pins"]
        }
        fields = _ignored_fields(c, rd, {"rot": 0.0, "layer": "top", **stored}, pins)
        if fields:
            ignored[rd] = fields

    def _catalog_documents(self):
        numbers = {
            str(c["part"]) for c in self.design.board["components"] if c.get("part")
        }
        if not numbers:
            self.design.parts = self.design.footprints = None
            return
        found = {
            n: {k: p.get(k) for k in ("description", "params", "basic")}
            for n in numbers
            if (p := pcb_catalog.part(n)) is not None
        }
        self.design.parts = {
            "parts": found,
            "missing": sorted(set(numbers) - found.keys()),
        }
        footprint_numbers = {n.strip().upper() for n in numbers}
        fps = {
            n: rows.export_footprint_row(n, fp)
            for n in footprint_numbers
            if (fp := self.part_footprint_get(n)) is not None
        }
        self.design.footprints = {"board": self.design.slug, "footprints": fps}
        if missing := sorted(footprint_numbers - fps.keys()):
            self.design.footprints["missing"] = missing

    def pcb_upsert_net_classes(self, ref_id, classes, *, conn):
        for name, rules in classes.items():
            name = str(name).strip()
            if not name:
                raise ValueError("pcb net_class needs a name")
            validate_class_voltage(name, rules)
            self.design.board.setdefault("net_classes", {})[name] = dict(rules or {})
        return len(classes)

    def pcb_upsert_roles(self, ref_id, roles, *, conn):
        for name, voltage, fanout in rows.normalize_roles(roles):
            role = {"name": name}
            if voltage is not None:
                role["voltage"] = voltage
            if fanout != 1:
                role["fanout"] = fanout
            self.design.board.setdefault("roles", {})[name] = role

    def pcb_set_board_profile(self, ref_id, profile, *, conn):
        super().pcb_set_board_profile(ref_id, profile)

    def pcb_apply_planes(self, ref_id, declarations, *, conn):
        return self._planes(declarations, "planes")

    def _all_planes(self):
        return [
            *(self.design.board.get("planes") or []),
            *((self.design.routes or {}).get("planes") or []),
        ]

    def _planes(self, declarations, section):
        layers = [e["name"] for e in local._stackup(self.design.board)]
        nets = {n["name"] for n in self.design.board["nets"]}
        derived = []
        authored = []
        for r in declarations:
            source = r.get("source") or "authored"
            if source not in ("authored", "derived"):
                raise BadInput(
                    f"planes: {r['layer']}/{r['net']}: source {source!r} is neither 'authored' nor 'derived'; nothing was stored",
                    next="drop 'source' for an instruction of yours",
                    options=["authored", "derived"],
                )
            (derived if source == "derived" else authored).append(r)
        for row in authored:
            if row["layer"] not in layers:
                raise BadInput(
                    f"{section} layer {row['layer']!r} is not in this board's stackup — a plane on it would be stored and never poured; nothing was stored",
                    next="name a copper layer of the stackup, or set meta.stackup_layers / meta.stackup_preset first",
                    options=layers,
                )
        missing = [r for r in authored if r["net"] not in nets]
        if missing:
            first = missing[0]
            raise BadInput(
                f"{section} "
                + "; ".join(f"{r['layer']}: no net {r['net']!r}" for r in missing)
                + " — author the net in this batch (nets=[{'name': ...}]) before declaring a plane for it, or drop the declaration; nothing was stored",
                next=render_verb(
                    "put", "pcb", op="plane_net", layer=first["layer"], net=first["net"]
                )
                + " once the net exists",
            )
        for r in authored:
            clash = planes.whole_board_plane_conflict(
                self._all_planes(), r["layer"], r["net"]
            )
            if clash is not None and r.get("region") is None:
                raise BadInput(
                    f"{section} layer {r['layer']!r} would carry {r['net']!r} and {clash['net']!r} — a layer is one sheet of copper; nothing was stored",
                    next="declare one whole-board net per layer, or move one to another layer",
                    options=[n for n in layers if n != r["layer"]],
                )
            design_ops.assign_plane(
                self.design, r["layer"], r["net"], r.get("priority")
            )
            for plane in self.design.board["planes"]:
                if (plane["layer"], plane["net"]) == (r["layer"], r["net"]):
                    plane.update(_present(r, ("region", "region_hint")))
            self.design.board["planes"].sort(key=canonical_json)
        for r in derived:
            if r["layer"] not in layers:
                raise BadInput(
                    f"planes: layer {r['layer']!r} is not in this board's stackup; nothing was stored",
                    options=layers,
                )
            if r["net"] not in nets:
                raise BadInput(
                    f"planes: {r['layer']}: no net {r['net']!r}; nothing was stored",
                    next="author the net in this batch (nets=[{'name': ...}])",
                )
            if not any(
                (p["layer"], p["net"]) == (r["layer"], r["net"])
                for p in self._all_planes()
            ):
                if self.design.routes is None:
                    self.design.routes = {
                        "for": self.design.revision(),
                        "routes": {},
                        "planes": [],
                        "copper": [],
                    }
                    self.keep_routes = True
                row = _present(r, ("layer", "net", "region", "region_hint", "source"))
                if r.get("priority"):
                    row["priority"] = r["priority"]
                self.design.routes["planes"].append(row)
                self.design.routes["planes"].sort(key=canonical_json)
        return len(declarations)
