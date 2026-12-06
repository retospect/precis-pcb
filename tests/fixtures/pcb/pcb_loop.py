"""The local PCB dev loop's driver — ``scripts/pcb-loop`` runs this in
the dev container on this worktree's dev DB (``precis_dev``, local
Postgres). No MCP server, no prod, no deploy: the same code path the
jobs run, executed in-process.

One iteration: import an ``.epro2`` into a fresh dev slug →
``placer='topo'`` place job → DRC → SVG renders (topo placement,
sketch, board) → ``summary.md`` + ``metrics.json``. Per-stage wall
times land in both outputs; the loop's job is to make every stage land
cleanly in a few minutes.

Route is the slice-5 realiser inside the place job (topo is the only
router — vroute deleted 2026-10-25): the ``placer='topo'`` job commits
the pose, routes it in-process and writes copper + ``pcb_routes`` rows.
The loop reads the route counts back off the job ref's
``meta.topo_run.route`` and reports unrouted nets + the realized via
count; it never enqueues an ``op='route'`` job (none exists).

Reuses the topo bench's helpers (``tests.fixtures.pcb.topo_bench``) so
loop numbers and bench numbers come from the same measurement code.

Run inside the container: ``python -m tests.fixtures.pcb.pcb_loop
--board <epro2> --slug <slug> --out <dir> [--seed N] [--effort N]
[--skip-place]``.
"""

from __future__ import annotations

import collections
from typing import Any

from precis.store import Store
from precis_pcb.capabilities import capability_for
from precis_pcb.drc import process_for_stackup
from precis_pcb.handler import PcbHandler
from precis_pcb.rules import resolve_net_rules
from tests.fixtures.pcb import topo_bench as tb

#: TopoStage fields mirrored into metrics["place"].
_STAGE_FIELDS = (
    "crossings_start",
    "crossings",
    "evals",
    "evals_per_s",
    "airwire_mm",
    "place_s",
    "shove_mm",
    "shove_rounds",
    "legalize_mm",
    "legalize_left",
)


#: Power-copper floors for the widen stage (handoff numbers): tracks
#: never narrower than this, vias never smaller — a net's resolved or
#: declared width only ever RAISES the target.
_WIDEN_TRACK_FLOOR_MM = 0.5
_WIDEN_VIA_FLOOR_MM = 0.8


def _widen_power_copper(store: Store, pcb: PcbHandler, ref: Any) -> dict[str, Any]:
    """Widen the route's GND/power copper before final DRC (loop
    quality ask): each power net's tracks grow to
    ``max(0.5, declared width_mm, rules-resolved width_mm)`` and its
    vias to ``max(0.8, rules-resolved via_dia_mm)``, then the DERIVED
    ``pcb_copper`` rows are rewritten wholesale via
    ``SELECT pcb_copper`` + ``pcb_copper_replace`` — never
    ``pcb_copper_list`` back in, which would persist its unioned
    authored fixed copper into the derived table. DRC brackets the
    rewrite so the pre/post numbers land in the report."""
    pcb, _ = pcb._read_target(ref.slug, edit=True)
    edit = store = pcb.store
    before = edit.design.revision()
    design = store.pcb_load(ref.id)
    board = design["board"]
    out: dict[str, Any] = {"changed": 0}
    if board is None:
        out["note"] = "no board"
        return out
    board_id = int(board["board_id"])
    nets = design.get("nets") or []
    power = tb.power_net_names(nets)
    out["power_nets"] = sorted(power)
    if not power:
        return out
    routes = edit.design.routes
    if routes is None or routes["for"] != before:
        return out
    # Work on copies so the opening DRC reads the original copper.
    widened = [dict(row) for row in routes["copper"]]
    geometry = [(row["ctype"], row["layer"], row.get("net"), row) for row in widened]
    if not geometry:
        return out
    caps = capability_for(process_for_stackup(board.get("stackup") or []))
    net_classes = design.get("net_classes") or {}
    stack_layers = [str(ly["name"]) for ly in board.get("stackup") or []]
    outer = {stack_layers[0], stack_layers[-1]} if stack_layers else set()

    def targets(net: dict[str, Any]) -> tuple[float, float, float]:
        cls = str(net.get("net_class") or "")
        overrides = net_classes.get(cls)
        current = net.get("est_current_a")
        outer_r = resolve_net_rules(
            cls,
            layer_is_outer=True,
            fab_caps=caps,
            overrides=overrides,
            current_a=current,
        )
        inner_w = resolve_net_rules(
            cls,
            layer_is_outer=False,
            fab_caps=caps,
            overrides=overrides,
            current_a=current,
        ).track_width_mm
        declared = float(net.get("width_mm") or 0.0)
        floor = max(_WIDEN_TRACK_FLOOR_MM, declared)
        return (
            max(floor, outer_r.track_width_mm),
            max(floor, inner_w),
            max(_WIDEN_VIA_FLOOR_MM, outer_r.via_dia_mm or 0.0),
        )

    want = {str(n["name"]): targets(n) for n in nets if str(n.get("name")) in power}
    per_net: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {"tracks": 0, "vias": 0, "mm": 0.0}
    )
    for ctype, layer, net_name, g in geometry:
        name = str(net_name)
        w_outer, w_inner, w_via = want.get(name, (0.0, 0.0, 0.0))
        if ctype == "track" and name in power:
            want_w = w_outer if str(layer) in outer else w_inner
            per_net[name]["mm"] += float(tb._track_length(g.get("segments") or ()))
            if float(g.get("width_mm") or 0.0) < want_w:
                g["width_mm"] = want_w
                per_net[name]["tracks"] += 1
        elif ctype == "via" and name in power:
            if float(g.get("dia_mm") or 0.0) < w_via:
                g["dia_mm"] = w_via
                per_net[name]["vias"] += 1
    changed = sum(v["tracks"] + v["vias"] for v in per_net.values())
    out.update(
        {"changed": changed, "per_net": {k: dict(v) for k, v in per_net.items()}}
    )
    if changed:
        # DRC brackets the wholesale rewrite: pre numbers read the
        # route's copper, post numbers read the widened one.
        out["drc_pre"] = _drc_errors(store, pcb, ref)
        routes["copper"] = widened
        out["drc_post"] = _drc_errors(store, pcb, ref)
        edit.commit(before, "route")
    return out


def _drc_errors(store: Store, pcb: PcbHandler, ref: Any) -> int:
    """One recorded DRC run's error count — the widen stage's pre/post
    bracket."""
    pcb._drc_run(ref.id, store.pcb_load(ref.id), record=True)
    _run, findings = store.pcb_drc_findings_latest(ref.id)
    errors, _warns, _keys = tb._split_findings(findings)
    return sum(errors.values())
