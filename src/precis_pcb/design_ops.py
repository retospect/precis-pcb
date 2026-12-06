"""Work on a pcb design that lives as files (``docs/design-files.md``).

A design in a :class:`~mcp_dispatch_store.DocumentStore` is loaded, changed
by one operation and written back, naming the revision it was read at: a
design that was changed meanwhile is not overwritten. No database is read or
written. Placing, routing and checking run in :mod:`precis_pcb.local`, the
kernel a board script uses on a laptop.

The operations carry the names and the argument keys of
``put(kind='pcb', op=...)``:

``move``         a part's pose (``refdes``, ``x``, ``y``, ``rot``, ``side``,
                 ``fixed``), or several (``moves``)
``plane_net``    give a layer to a net (``layer``, ``net``, ``priority``)
``class_rules``  the rules of a net class (``name``, ``rules``)
``profile``      the fab profile (``profile``)
``phase``        the phase the author claims (``phase``; null withdraws it)
``place``        place the parts (the anneal; ``seed``, ``iters``, ``groups``)
``route``        route the board as placed (``hv_weight``)
``rip``          take back the route of one net (``net``)
``check``        check the board as placed and routed (``phase``)

A change of the board, placement or construction trace is a new revision. By the
rule of the form the routes and the checks of the old one are then
stale, and nothing here has to rip them.

    python -m precis_pcb.design_ops --root DIR SLUG OP [KEY=VALUE ...]

``VALUE`` is JSON when it reads as JSON, text otherwise.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import json
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mcp_dispatch_store import (
    BadDocument,
    DirectoryStore,
    DocumentMissing,
    DocumentStore,
    Restore,
    RevisionConflict,
    Write,
    canonical_json,
)

from precis.errors import BadInput
from precis.utils.units import parse_angle_deg
from precis_pcb import drc as pcb_drc
from precis_pcb import generators as pcb_generators
from precis_pcb import ir as pcb_ir
from precis_pcb import local
from precis_pcb import optimize as pcb_optimize
from precis_pcb import planes as pcb_planes
from precis_pcb import profiles as pcb_profiles
from precis_pcb import realize as pcb_realize
from precis_pcb.design_files import (
    DESIGN,
    LOG,
    Design,
    DesignError,
    append_log,
    content_hash,
    design_revision,
    load_design,
    validate,
    write_design,
)
from precis_pcb.rules import clearance_rule_problems

#: What ``op='move'`` of the database takes and the move on design files
#: does not. The first four are keys of the part's row in the board member and
#: are changed there; a room is a feature named by its database id, which
#: the files do not have.
_MOVE_IN_THE_BOARD = ("max_travel_mm", "label_spot", "fixed_side", "group_fixed")
_MOVE_NOT_HERE = (*_MOVE_IN_THE_BOARD, "room_id")

#: A pose that differs by less than this is the same pose (mm, degrees).
_SAME_POSE = 1e-6


@dataclass(frozen=True)
class Done:
    """What one operation did: its report, and the revision of the design
    before and after. The two are the same when only derived documents
    changed (``route``, ``rip``, ``check``)."""

    slug: str
    op: str
    text: str
    before: str
    after: str


# --- the design as the kernel takes it ------------------------------------------


def _catalog(design: Design) -> dict[str, dict[str, Any]]:
    """The catalogue footprints of ``footprints.json``, by part number."""
    rows = (design.footprints or {}).get("footprints") or {}
    return {
        str(lcsc).strip().upper(): row
        for lcsc, row in rows.items()
        if isinstance(row, dict) and row.get("pads")
    }


def _current_routes(design: Design) -> dict[str, Any] | None:
    """The routes member when it is of the design as it is, else None."""
    routes = design.routes
    if routes is None or routes.get("for") != design.revision():
        return None
    return routes


def _kernel_batch(design: Design, *, derived: bool = False) -> dict[str, Any]:
    """The batch :mod:`precis_pcb.local` builds the board from: the batch of
    the files with the poses, the board row's own keys laid over its
    ``meta`` (the kernel reads the board's meta where the database reads
    the board row), and the fixed copper of the placement member.
    ``derived``: with the planes a current route run assigned."""
    batch = copy.deepcopy(design.batch())
    batch["meta"] = {
        **(batch.get("meta") or {}),
        **copy.deepcopy(design.board_meta or {}),
        "slug": design.slug,
    }
    if design.generated is not None:
        for output in design.generated.values():
            for key in ("features", "measures"):
                batch[key] = list(batch.get(key) or []) + copy.deepcopy(output[key])
        batch["generators"] = [
            g
            for g in batch.get("generators") or []
            if g["name"] not in design.generated
        ]
    if design.fixed_copper:
        batch["fixed_copper"] = copy.deepcopy(design.fixed_copper)
    routes = _current_routes(design) if derived else None
    if routes is not None and routes.get("planes"):
        batch["planes"] = list(batch.get("planes") or []) + copy.deepcopy(
            routes["planes"]
        )
    return batch


def _graph(design: Design) -> dict[str, Any]:
    try:
        return local.batch_to_graph(_kernel_batch(design), footprints=_catalog(design))
    except local.LocalError as exc:
        raise BadInput(f"pcb: {design.slug} cannot be read: {exc}") from exc


def _layer_names(graph: dict[str, Any]) -> list[str]:
    return [str(entry.get("name")) for entry in graph["board"]["stackup"]]


def _refuse_unbuildable(design: Design, what: str) -> None:
    """Refuse a change after which the kernel cannot build the board."""
    if not (design.board.get("components") or design.board.get("generators")):
        return
    try:
        local.authored(_kernel_batch(design), catalog=_catalog(design), ready=False)
    except (local.LocalError, BadInput, ValueError) as exc:
        raise BadInput(
            f"pcb: {what} would leave a board that cannot be built: {exc}",
            next="nothing was changed",
        ) from exc


def _unplaced(design: Design) -> list[str]:
    out = []
    for c in design.batch().get("components") or []:
        if c.get("x") is None or c.get("y") is None:
            out.append(str(c.get("refdes")))
    return sorted(out)


def _refuse_unplaced(design: Design, op: str) -> None:
    missing = _unplaced(design)
    if missing:
        shown = ", ".join(missing[:8]) + (" …" if len(missing) > 8 else "")
        raise BadInput(
            f"op='{op}' needs every part placed; without a pose: {shown}",
            next="op='place' places them, op='move' places one",
        )


def _plain(value: Any) -> Any:
    """A value of the kernel as JSON carries it."""
    return json.loads(json.dumps(value, default=float))


# --- move ----------------------------------------------------------------------


def _pose_change(src: dict[str, Any]) -> dict[str, Any]:
    change: dict[str, Any] = {}
    for k in ("x", "y"):
        if src.get(k) is not None:
            change[k] = float(src[k])
    for k in ("rot_deg", "rot"):  # degrees, or text with a unit
        if src.get(k) is not None:
            change["rot"] = parse_angle_deg(src[k], arg_name=k, bare="degrees")
            break
    return change


def _move_entries(args: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    example = (
        '"op": "move", "moves": [{"refdes": "U1", "x": 10.0, "y": 5.0, "rot": 90}]'
    )
    if "moves" in args:
        raw = args["moves"]
        if not isinstance(raw, list) or not raw:
            raise BadInput(
                "op='move' args.moves must be a non-empty list of poses", next=example
            )
        entries = []
        for item in raw:
            rd = str(item.get("refdes") or "").strip() if isinstance(item, dict) else ""
            change = _pose_change(item) if isinstance(item, dict) else {}
            if not rd or not change:
                raise BadInput(
                    f"op='move' moves entry {item!r} needs refdes and at least "
                    "one of x / y / rot",
                    next=example,
                )
            entries.append((rd, change))
        return entries
    refdes = str(args.get("refdes") or "").strip()
    if not refdes:
        raise BadInput(
            "op='move' needs args.refdes",
            next='"op": "move", "refdes": "U1", "x": 10.0, "y": 5.0, "rot": 90',
        )
    not_here = [k for k in _MOVE_NOT_HERE if k in args]
    if not_here:
        in_the_board = [k for k in not_here if k in _MOVE_IN_THE_BOARD]
        raise BadInput(
            "op='move' on design files takes x / y / rot / side / fixed, not "
            + ", ".join(not_here)
            + (
                f"; {', '.join(in_the_board)} is a key of the part's row in "
                "design.json.board and is changed there"
                if in_the_board
                else ""
            )
            + (
                "; room_id names a feature by its database id, which the "
                "files do not have"
                if "room_id" in not_here
                else ""
            ),
        )
    change = _pose_change(args)
    if "fixed" in args:
        change["fixed"] = None if args["fixed"] is None else str(args["fixed"])
    if args.get("side") is not None:
        side = str(args["side"]).strip().lower()
        if side not in ("top", "bottom"):
            raise BadInput(f"op='move' side={side!r}", options=["top", "bottom"])
        change["layer"] = side
    if not change:
        raise BadInput(
            "op='move' needs at least one of x / y / rot / side / fixed",
            next='"op": "move", "refdes": "U1", "fixed": "xy"',
        )
    return [(refdes, change)]


def _generated(design: Design) -> dict[str, str]:
    """The parts a generator made, each with the name of its generator."""
    owned: dict[str, str] = {}
    for g in design.board.get("generators") or []:
        expansion = pcb_generators.expand(
            str(g["generator"]), str(g["name"]), dict(g.get("params") or {})
        )
        for c in expansion.components:
            owned[str(c.get("refdes") or "").strip()] = str(g["name"])
    return owned


def _pose_sides(
    before: dict[str, Any],
    after: dict[str, Any],
    moved: list[str],
    catalog: dict[str, dict[str, Any]],
) -> tuple[list[Any], list[Any]]:
    """Each moved part on the board before and on the board after, as
    :func:`precis_pcb.optimize.pose_delta` takes them."""
    sides = []
    for batch in (before, after):
        board = local.pose_ir(batch, catalog=catalog)
        engine = pcb_optimize.OptimizeEngine(board, pcb_optimize.OptimizeConfig())
        index = {str(r): i for i, r in enumerate(board.instance_refdes)}
        side = []
        for refdes in moved:
            i = index[refdes]
            x, y = float(board.inst_x[i]), float(board.inst_y[i])
            if math.isnan(x) or math.isnan(y):
                continue  # not placed: nothing to judge
            rot = float(board.inst_rot[i])
            side.append(((engine, i, refdes), (x, y, 0.0 if math.isnan(rot) else rot)))
        sides.append(side)
    return sides[0], sides[1]


def _op_move(design: Design, args: dict[str, Any]) -> str:
    """The pose of a part, judged as ``op='move'`` of the database judges
    it: a conflict the move adds or deepens (a courtyard on another part or
    on a hole, a land on an authored via, a part off the board) refuses
    it; one that stood before does not."""
    entries = _move_entries(args)
    known = {str(c.get("refdes")) for c in design.board.get("components") or []}
    generated = _generated(design)
    for refdes, _change in entries:
        if refdes not in known:
            raise BadInput(
                f"pcb instance {refdes!r} not found in {design.slug!r}",
                options=sorted(known)[:20],
            )
        if refdes in generated:
            raise BadInput(
                f"pcb: {refdes} was made by generator {generated[refdes]!r}; its "
                "fixed copper moves with it as one group, which the operations on "
                "design files do not do",
                next="move it through the database (op='move'), or change the "
                "generator's params",
            )
    before = _kernel_batch(design)
    for refdes, change in entries:
        pose = design.poses.setdefault(refdes, {})
        for key, value in change.items():
            if key == "fixed" and value is None:
                pose.pop("fixed", None)
            else:
                pose[key] = value
    moved = [rd for rd, change in entries if {"x", "y", "rot", "layer"} & change.keys()]
    standing: list[tuple[str, str, str, str]] = []
    if moved:
        try:
            sides = _pose_sides(before, _kernel_batch(design), moved, _catalog(design))
        except local.LocalError as exc:
            raise BadInput(f"pcb: the move cannot be judged: {exc}") from exc
        problems, standing = pcb_optimize.pose_delta(*sides, skip={})
        if problems:
            raise BadInput(
                "pcb: this move would leave an invalid board: "
                + "; ".join(
                    f"{rule}: {rd} with {other}{sfx}"
                    for rule, rd, other, sfx in problems
                ),
                next="pick a pose clear of these, or run op='place' to let the "
                "placer find one — nothing was changed",
            )
    body = "\n".join(f"# {refdes} moved — {change}" for refdes, change in entries)
    if standing:
        body += (
            f"\nboard still has {len(standing)} conflict(s) the move did not add: "
            + "; ".join(
                f"{rule}: {rd} with {other}" for rule, rd, other, _ in standing[:5]
            )
        )
    return body


# --- what the board is ------------------------------------------------------------


def _plane_rows(design: Design) -> list[dict[str, Any]]:
    """Every plane assignment of the design as ``pcb_planes`` rows: the
    ``plane_net`` features and the ``planes`` section of the batch
    (authored), and those a current route run derived."""
    rows = [
        {**r, "source": "authored"}
        for r in pcb_planes.plane_rows_from_features(design.board.get("features") or [])
    ]
    rows += [
        {"region": None, **p, "source": "authored"}
        for p in design.board.get("planes") or []
    ]
    routes = _current_routes(design)
    rows += [
        {"region": None, **p, "source": str(p.get("source") or "derived")}
        for p in (routes or {}).get("planes") or []
    ]
    return rows


def assign_plane(design: Design, layer: str, net: str, priority: int | None) -> None:
    planes = [dict(p) for p in design.board.get("planes") or []]
    row = next(
        (p for p in planes if p.get("layer") == layer and p.get("net") == net), None
    )
    if row is None:
        row = {"net": net, "layer": layer}
        # What a route run derived for this layer and net becomes the
        # author's, with its region and its priority.
        derived = (design.routes or {}).get("planes") or []
        for found in derived:
            if found.get("layer") == layer and found.get("net") == net:
                row.update({k: v for k, v in found.items() if k != "source"})
        if design.routes is not None:
            design.routes["planes"] = [
                p
                for p in derived
                if not (p.get("layer") == layer and p.get("net") == net)
            ]
        planes.append(row)
    if priority == 0:
        row.pop("priority", None)
    elif priority is not None:
        row["priority"] = priority
    design.board["planes"] = sorted(planes, key=canonical_json)


def _op_plane_net(design: Design, args: dict[str, Any]) -> str:
    layer = str(args.get("layer") or "").strip()
    net = str(args.get("net") or "").strip()
    if not (layer and net):
        raise BadInput(
            "op='plane_net' needs args.layer and args.net",
            next='"op": "plane_net", "layer": "In1.Cu", "net": "GND"',
        )
    graph = _graph(design)
    layer_names = _layer_names(graph)
    if layer not in layer_names:
        raise BadInput(
            f"layer {layer!r} is not in this board's stackup", options=layer_names
        )
    conflict = pcb_planes.whole_board_plane_conflict(_plane_rows(design), layer, net)
    if conflict is not None:
        raise BadInput(
            f"layer {layer!r} already carries plane net {conflict['net']!r} "
            f"({conflict['source']}) — a layer is one sheet of copper, so "
            "reassign it or pick a different layer",
            options=[n for n in layer_names if n != layer],
        )
    priority = args.get("priority")
    if priority is not None and (
        isinstance(priority, bool) or not isinstance(priority, int)
    ):
        raise BadInput(
            f"pcb: priority must be an integer (got {priority!r})",
            next='"op": "plane_net", "layer": "In1.Cu", "net": "GND", "priority": 10',
        )
    nets = sorted(str(n["name"]) for n in graph.get("nets") or [])
    if net not in nets:
        raise BadInput(f"net {net!r} not found in {design.slug!r}", options=nets[:20])
    assign_plane(design, layer, net, priority)
    _refuse_unbuildable(design, f"plane {layer} for {net}")
    return (
        f"# {net} assigned to plane layer {layer}\n"
        "Takes effect on the next op='route': its pins drop to the plane "
        "instead of being routed."
    )


def _op_class_rules(design: Design, args: dict[str, Any]) -> str:
    name = str(args.get("name") or "").strip()
    rules = args.get("rules")
    if not name or not isinstance(rules, dict):
        raise BadInput(
            "op='class_rules' needs args.name and args.rules (a dict)",
            next='"op": "class_rules", "name": "i2c", "rules": {"clearance_mm": 0.2}',
        )
    graph = _graph(design)
    layers = _layer_names(graph)
    classes = set(design.board.get("net_classes") or {}) | {name}
    problems = clearance_rule_problems(name, rules, layers=layers, classes=classes)
    if problems:
        raise BadInput(
            "net-class clearance rules refused: " + "; ".join(problems),
            next="name copper layers of this board's stackup and net classes the "
            "design defines — nothing was changed",
            options=layers,
        )
    named = rules.get("layers")
    if isinstance(named, list | tuple) and named:
        routable = [
            str(e.get("name"))
            for e in graph["board"]["stackup"]
            if pcb_ir.layer_is_routable(e)
        ]
        unroutable = [str(n) for n in named if str(n) not in routable]
        if unroutable:
            raise BadInput(
                f"class {name!r} names layer(s) {unroutable} that this board's "
                f"stackup does not route on (routable: {routable}); the router "
                "would silently drop them",
                options=routable,
            )
    design.board.setdefault("net_classes", {})[name] = copy.deepcopy(rules)
    _refuse_unbuildable(design, f"the rules of class {name!r}")
    return f"# net class {name!r} rules set: {rules}"


def _op_profile(design: Design, args: dict[str, Any]) -> str:
    names = list(pcb_profiles.profile_names())
    profile = str(args.get("profile") or "").strip().lower()
    if profile not in names:
        raise BadInput(
            f"op='profile' profile={profile!r} not recognized", options=names
        )
    if profile == pcb_profiles.DEFAULT_PROFILE:
        design.board.pop("profile", None)
    else:
        design.board["profile"] = profile
    _refuse_unbuildable(design, f"profile {profile}")
    return f"{design.slug}: profile = {profile}"


def _op_phase(design: Design, args: dict[str, Any]) -> str:
    raw = args.get("phase")
    if raw is None:
        design.phase = None
        return (
            f"{design.slug}: phase claim cleared — a check derives it "
            "(placed or routed from the files; fab is never derived)"
        )
    phase = str(raw).strip().lower()
    if phase not in pcb_drc.PHASES:
        raise BadInput(
            f"op='phase' phase={phase!r} not recognized", options=list(pcb_drc.PHASES)
        )
    design.phase = phase
    return f"{design.slug}: phase = {phase} (authored)"


# --- place, route, rip, check --------------------------------------------------------


def _op_place(design: Design, args: dict[str, Any]) -> str:
    placer = str(args.get("placer") or "anneal").strip().lower()
    if placer != "anneal":
        raise BadInput(
            f"op='place' on design files runs the anneal; placer={placer!r} runs "
            "as a job of the database, or offline as precis_pcb.local.topo_place",
            options=["anneal"],
        )
    seed = int(args.get("seed") or 1)
    iters = args.get("iters")
    placed = local.place(
        _kernel_batch(design),
        seed=seed,
        iters=None if iters is None else int(iters),
        groups=bool(args.get("groups")),
        catalog=_catalog(design),
    )
    for refdes, (x, y, rot) in sorted(placed.poses.items()):
        design.poses.setdefault(refdes, {}).update(
            {"x": round(x, 6), "y": round(y, 6), "rot": round(rot, 6)}
        )
    design.last_place = {
        "placer": "anneal",
        "seed": seed,
        "iters": placed.iters,
        "cost_before": placed.cost_before,
        "cost_after": placed.cost_after,
        "crossings": placed.crossings,
    }
    return "# " + placed.summary()


def _op_route(design: Design, args: dict[str, Any]) -> str:
    _refuse_unplaced(design, "route")
    batch = _kernel_batch(design)
    catalog = _catalog(design)
    placement = local.authored(batch, catalog=catalog)
    routed = local.route(
        batch, placement=placement, hv_weight=float(args.get("hv_weight") or 0.0)
    )
    # The router may push a part to make room. The copper is then of the
    # poses it reports, so these are the poses of the design.
    pushed = []
    for refdes, (x, y, rot) in sorted(routed.poses.items()):
        pose = design.poses.setdefault(refdes, {})
        was = (pose.get("x"), pose.get("y"), pose.get("rot") or 0.0)
        if any(
            a is None or abs(float(a) - b) > _SAME_POSE
            for a, b in zip(was, (x, y, rot), strict=True)
        ):
            pose.update({"x": round(x, 6), "y": round(y, 6), "rot": round(rot, 6)})
            pushed.append(refdes)
    design.routes = {
        "for": design.revision(),
        "routes": {
            name: {"status": row.get("status"), "note": row.get("note")}
            for name, row in sorted(routed.nets.items())
        },
        "copper": _plain(
            pcb_realize.result_copper_rows(
                routed.result, routed.ir, routed.design.layer_names
            )
        ),
        "planes": [],
        "last_route": {"digest": _plain(routed.digest)},
    }
    body = "# " + routed.summary()
    if pushed:
        body += f"\nthe router moved {len(pushed)} part(s) to make room: " + ", ".join(
            pushed
        )
    return body


def _op_rip(design: Design, args: dict[str, Any]) -> str:
    net = str(args.get("net") or "").strip()
    if not net:
        raise BadInput("op='rip' needs args.net", next='"op": "rip", "net": "SDA"')
    routes = design.routes
    row = ((routes or {}).get("routes") or {}).get(net)
    if routes is None or row is None or row.get("status") == "unrouted":
        raise BadInput(f"net {net!r} has no route to rip (already unrouted)")
    rip_route(routes, net)
    return f"# ripped {net} — back to unrouted"


def rip_route(routes: dict[str, Any], net: str) -> None:
    row = routes["routes"][net]
    cleared = {**row, "status": "unrouted"}
    for key in ("tree", "topology", "layer_assign", "fail", "note"):
        if key in cleared:
            cleared[key] = None
    routes["routes"][net] = cleared
    routes["copper"] = [c for c in routes["copper"] if c.get("net") != net]
    if isinstance(routes.get("last_route"), dict):
        last = routes["last_route"]
        last["ripped"] = int(last.get("ripped") or 0) + 1


def _op_check(design: Design, args: dict[str, Any], at: str | None) -> str:
    """Run the same DRC and ERC check as the database, recording in memory."""
    from precis_pcb import check_run
    from precis_pcb.design_reader import DesignReader

    claimed = args.get("phase")
    if claimed is not None and str(claimed).strip().lower() not in pcb_drc.PHASES:
        raise BadInput(
            f"op='check' phase={claimed!r} not recognized", options=list(pcb_drc.PHASES)
        )
    reader = DesignReader(design, at=at)
    graph = reader.pcb_graph(1)
    phase = (
        str(claimed).strip().lower()
        if claimed is not None
        else check_run.design_phase(graph)
    )
    ran = check_run.run(
        reader,
        1,
        graph,
        eval_phase=phase,
        eval_phase_claimed=claimed is not None,
        erc=True,
        record=True,
    )
    assert ran is not None  # an explicit evaluation always returns a verdict
    errors = sum(1 for f in ran.findings if f.severity == "error")
    header = (
        f"# {design.slug}: check {ran.run_id}, phase {phase}, "
        f"{len(ran.findings)} finding(s), {errors} error(s)"
        + (
            ""
            if _current_routes(design) is not None
            else "; no routes of this revision"
        )
    )
    return local.findings_text(ran.findings, header=header)


OPS: dict[str, Callable[[Design, dict[str, Any]], str]] = {
    "move": _op_move,
    "plane_net": _op_plane_net,
    "class_rules": _op_class_rules,
    "profile": _op_profile,
    "phase": _op_phase,
    "place": _op_place,
    "route": _op_route,
    "rip": _op_rip,
}

#: The operations by name, ``check`` among them.
OP_NAMES = (*OPS, "check", "history", "undo")


def apply(design: Design, args: dict[str, Any], *, at: str | None = None) -> str:
    """Do the operation ``args['op']`` on ``design`` and return its report.
    :class:`precis.errors.BadInput` or
    :class:`precis_pcb.local.LocalError` when it is refused; the design is
    then as it was."""
    op = str(args.get("op") or "").strip()
    if op in ("history", "undo"):
        raise BadInput(
            f"op={op!r} reads the earlier states of the design in its store: "
            "run() does it, not apply() on a loaded design",
        )
    if op != "check" and op not in OPS:
        raise BadInput(
            f"op={op!r} is not an operation on design files; the others of "
            "put(kind='pcb') need the database",
            options=list(OP_NAMES),
        )
    work = copy.deepcopy(design)
    text = _op_check(work, args, at) if op == "check" else OPS[op](work, args)
    for part in dataclasses.fields(Design):
        setattr(design, part.name, getattr(work, part.name))
    return text


def _versions(store: DocumentStore, design: Design):
    """Versions of this incarnation, paired with the log entry for each write."""
    versions = []
    for version in store.versions(f"{design.slug}/{DESIGN}"):
        if version.revision is None:
            break
        versions.append(version)
    if not versions or versions[0].revision != design.stored[DESIGN]:
        raise RevisionConflict(
            f"{design.slug}/{DESIGN}",
            design.stored[DESIGN],
            versions[0].revision if versions else None,
        )
    # Work backwards so a restored value gets the fact for that occurrence.
    facts = [entry for entry in design.log if "version" in entry]
    for version in versions:
        entry = (
            facts.pop() if facts and facts[-1]["version"] == version.revision else {}
        )
        yield version, entry


def history(store: DocumentStore, slug: str, *, limit: int = 20) -> str:
    if type(limit) is not int or limit < 0:
        raise BadInput("history limit must be a non-negative integer")
    design = load_design(store, slug)
    versions = list(_versions(store, design))
    lines = []
    for index, (version, fact) in enumerate(versions[:limit]):
        parts = [str(len(versions) - index), fact.get("op", "write")]
        if fact.get("at") or version.at:
            parts.append(fact.get("at") or version.at.isoformat())
        if version.by is not None:
            parts.append(version.by)
        parts.append(f"version={version.revision}")
        for key in ("before", "after", "turn", "check_stamps"):
            if key in fact:
                parts.append(f"{key}={canonical_json(fact[key])}")
        if index == 0:
            parts.append("* current state")
        lines.append(" ".join(parts))
    if not store.history:
        lines.append("This store keeps no earlier states.")
    return "\n".join(lines)


def check_origins(log: list[dict[str, Any]]) -> dict[str, list[str | None]]:
    """Stamps retained when a handler edit projected a stale check as null."""
    origins = {}
    for entry in log:
        stamps = entry.get("check_stamps", {})
        if entry["op"] == "footprint":
            # The catalogue update survives a design undo. Keep its actual
            # old stamps in the log, but they cannot make a run fresh again.
            origins.update({run: [None, None] for run in stamps})
        else:
            origins.update(stamps)
    return origins


def project_check(
    check: dict[str, Any], stamp: list[str | None], revision: str, routed: str | None
) -> None:
    """Project a known check stamp onto the export of this design state."""
    current = stamp == [revision, routed]
    check["for"] = revision if current else None
    check["routes"] = routed if current else None


def undo(
    store: DocumentStore, slug: str, *, to: int | None = None, at: str | None = None
) -> Done:
    """Restore a design version and append its operation in the same unit."""
    if not store.history:
        raise BadInput("This store keeps no earlier states.")
    if to is not None and type(to) is not int:
        raise BadInput("undo to must be a change number")
    design = load_design(store, slug)
    versions = list(_versions(store, design))
    total = len(versions)
    n = total - 1 if to is None else to
    if to is None and n < 1:
        raise BadInput("Nothing to undo.")
    if not 1 <= n <= total:
        raise BadInput(f"No change {n}. Available changes are 1 through {total}.")
    version = versions[total - n][0].revision
    name = f"{slug}/{DESIGN}"
    if version == design.stored[DESIGN]:
        raise BadInput(f"The design is already as after change {n}.")
    value = store.read(name, version).json
    validate(value, "design", name)
    after = design_revision(value["board"], value["placement"], value.get("trace"))
    routed = content_hash(value["routes"]) if "routes" in value else None
    changes = [Restore(name, version, expect=design.stored[DESIGN])]
    origins = check_origins(design.log)
    lost = {}
    current_routes = design.routes_document()
    current_stamp = [
        design.revision(),
        content_hash(current_routes) if current_routes is not None else None,
    ]
    for check, filename in zip(
        design.checks,
        (k for k in design.stored if k.startswith("checks/")),
        strict=True,
    ):
        stamp = origins.get(check["run"])
        if [check["for"], check["routes"]] == current_stamp and current_stamp != [
            after,
            routed,
        ]:
            lost[check["run"]] = current_stamp
        if stamp and (check.get("phase") is not None or check is design.checks[-1]):
            revised = check.copy()
            project_check(revised, stamp, after, routed)
            if revised != check:
                changes.append(
                    Write(
                        f"{slug}/{filename}",
                        {"form": 1, **revised},
                        expect=design.stored[filename],
                    )
                )
    log_name = f"{slug}/{LOG}"
    log_revision = design.stored.get(LOG)
    raw = store.read(log_name, log_revision).data if log_revision else b""
    before = current_stamp[0]
    entry = dict(
        op="undo",
        at=at or datetime.now(UTC).isoformat(),
        before=before,
        after=after,
        version=version,
    )
    if lost:
        entry["check_stamps"] = lost
    changes.append(
        Write(log_name, append_log(raw, entry, log_name), expect=log_revision)
    )
    store.apply(changes)
    did = f"Undid change {total}." if to is None else f"Went to change {n}."
    return Done(
        slug,
        "undo",
        f"{did} The design is now as it was after change {n}.",
        before,
        after,
    )


def run(
    store: DocumentStore, slug: str, args: dict[str, Any], *, at: str | None = None
) -> Done:
    """Load the design ``slug``, do one operation and write it back. The
    write names the revision the design was read at, so a design changed
    meanwhile is not overwritten
    (:class:`~mcp_dispatch_store.RevisionConflict`). A store without history
    also records the operation in ``log.jsonl``. ``at`` gives its time (now by default)."""
    op = str(args.get("op") or "").strip()
    if op == "history":
        text = history(store, slug, limit=args.get("limit", 20))
        at_revision = load_design(store, slug).revision()
        return Done(slug, "history", text, at_revision, at_revision)
    if op == "undo":
        return undo(store, slug, to=args.get("to"), at=at)
    when = at if at is not None else datetime.now(UTC).isoformat(timespec="seconds")
    design = load_design(store, slug)
    before = design.revision()
    text = apply(design, args, at=when)
    after = design.revision()
    write_design(store, design, expect=before, op=op, at=when)
    return Done(slug=slug, op=op, text=text, before=before, after=after)


def _value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m precis_pcb.design_ops",
        description="One operation on a pcb design that lives as files.",
    )
    parser.add_argument("--root", required=True, help="the directory of the designs")
    parser.add_argument("slug")
    parser.add_argument("op", choices=OP_NAMES)
    parser.add_argument("args", nargs="*", metavar="KEY=VALUE")
    ns = parser.parse_args(argv)
    args: dict[str, Any] = {"op": ns.op}
    for item in ns.args:
        key, sep, value = item.partition("=")
        if not sep or not key:
            parser.error(f"{item!r}: expected KEY=VALUE")
        args[key] = _value(value)
    try:
        done = run(DirectoryStore(ns.root), ns.slug, args)
    except (
        BadInput,
        local.LocalError,
        DesignError,
        BadDocument,
        DocumentMissing,
        RevisionConflict,
    ) as exc:
        print(f"{ns.slug}: {exc}", file=sys.stderr)
        return 1
    print(done.text)
    if done.after == done.before:
        print(f"revision {done.after} (unchanged)")
    else:
        print(f"revision {done.before} -> {done.after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
