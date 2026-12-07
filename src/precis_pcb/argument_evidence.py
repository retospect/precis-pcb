"""Resolve one open question against the board, its measures and DRC evidence."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from itertools import combinations
from typing import Any

from precis.errors import BadInput
from precis.utils.notes import NoteSpec, open_questions
from precis_pcb import argue
from precis_pcb import check_run as pcb_check_run
from precis_pcb import eyes as pcb_eyes
from precis_pcb import profiles as pcb_profiles
from precis_pcb import resolved as pcb_resolved
from precis_pcb import selectables as pcb_selectables
from precis_pcb import session as pcb_session
from precis_pcb.design_jobs import JobEdit, selectable_rows

log = logging.getLogger(__name__)

#: Per-question evidence cap on DRC lines — a flooded evidence block
#: dilutes the one finding the argument is about.
_MAX_DRC_LINES = 15

#: One evidence finding, normalized across its two sources:
#: ``{rule, severity, where, detail, objects, margin_mm, source}`` —
#: ``source`` is ``"placement-drc"`` (fresh run) or
#: ``"full-drc <run_id[:12]>"`` (the last persisted geometric run, which
#: saw routed copper the placement pass has not).
Finding = dict[str, Any]


def _board_inputs(
    store: JobEdit, ref_id: int, design: dict[str, Any], graph: dict[str, Any]
) -> dict[str, Any] | None:
    """The shared board-side inputs the catalogue and the machinery both
    read — stackup/layers, outline, IR, footprint remap, copper. ``None``
    when the design has no board row yet (a fresh design before any
    route/generator pass): every consumer then degrades to the honest
    "nothing to check" note."""
    board = design.get("board") or {}
    board_id = board.get("board_id")
    if board_id is None:
        return None
    stackup = board.get("stackup") or []
    features = store.pcb_features_list(ref_id)
    outline = pcb_session.outline_from_features(features)
    fp_by_lcsc = store.pcb_footprints_for(ref_id)
    local_fps = store.pcb_local_footprints_for(ref_id)
    fixed_copper = store.pcb_fixed_copper_list(int(board_id))
    ir = pcb_session.build_ir(
        graph,
        outline=outline,
        mounting_holes=pcb_session.mounting_holes_from_features(features),
        footprints_by_lcsc=fp_by_lcsc,
        local_footprints_by_name=local_fps,
        fixed_copper=fixed_copper,
    )
    return {
        "board_id": int(board_id),
        "stackup": stackup,
        "layers": [str(layer.get("name")) for layer in stackup],
        "features": features,
        "outline": outline,
        "ir": ir,
        "footprints": pcb_session.footprints_by_refdes(
            ir,
            fp_by_lcsc,
            local_footprints_by_name=local_fps,
            local_names_by_refdes=pcb_session.local_footprint_names_by_refdes(graph),
        ),
        "fixed_copper": fixed_copper,
        "copper": store.pcb_copper_list(int(board_id)),
        "profile": pcb_profiles.board_profile(board.get("meta")),
        "capability": pcb_session.stackup_capability(
            stackup,
            pcb_profiles.board_profile(board.get("meta")),
            meta=board.get("meta"),
        ),
    }


def _catalogue(
    store: JobEdit,
    ref_id: int,
    slug: str,
    design: dict[str, Any],
    inp: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """The via/silk/outline/fiducial selection catalogue — key -> identity
    — the object handles resolve against. Built through
    :func:`precis_pcb.selectables.build` over a model assembled like the
    fab renders' (same pads, same furniture), so a handle the box stamped
    means the same object here. ``{}`` when the board is not renderable —
    object handles then resolve as unknown and are reported, never an
    error."""
    if inp is None:
        return {}
    # Local imports: realize/furniture carry shapely, which this module
    # deliberately keeps out of its import-time surface (session.py's own
    # lazy-import posture) — paid only when an object handle is in play.
    from precis_pcb import furniture as pcb_furniture
    from precis_pcb import realize as pcb_realize

    try:
        pads = pcb_realize.pads_for_ir(inp["ir"], inp["layers"], inp["footprints"])
        copper = inp["copper"]
        pads, silk_draws, _warnings, _census, copper = pcb_furniture.board_furniture(
            inp["ir"],
            pads,
            vias=[c for c in copper if c.get("ctype") == "via"],
            instance_sides={
                str(i.get("refdes")): str(i.get("layer") or "top")
                for i in design.get("instances") or []
            },
            copper=copper,
            outline=inp["outline"],
            layer_names=inp["layers"],
            slug=slug,
            clearance_mm=pcb_session.furniture_clearance_mm(inp["stackup"]),
            capability=inp["capability"],
            date=datetime.now(UTC).date().isoformat(),
            polarized=pcb_session.polarized_refdes(design),
            unpolarized=pcb_session.unpolarized_refdes(design),
            label_spots=pcb_session.label_spots(design),
            profile=inp["profile"],
        )
        model: dict[str, Any] = {
            "layers": inp["layers"],
            "outline": inp["outline"],
            "copper": copper,
            "pads": pads,
            "silkscreen": silk_draws,
        }
        tables = selectable_rows(design)
    except Exception as exc:
        log.warning("argue: object catalogue failed for %s: %s", slug, exc)
        return {}
    objects = pcb_selectables.build(
        model,
        instances=tables["pcb_instances"],
        components=tables["pcb_components"],
        pins=tables["pcb_pins"],
        nets=tables["pcb_nets"],
    )
    return {
        str(o.identity["key"]): dict(o.identity)
        for o in objects
        if o.identity.get("kind") in argue.OBJECT_PREFIXES
    }


def _machinery(
    store: JobEdit,
    ref_id: int,
    inp: dict[str, Any] | None,
) -> tuple[list[str], list[Finding]]:
    """The machinery evidence for the run — ``(notes, findings)``.

    Two DRC sources, both worker-legal: a FRESH placement DRC run (the
    same check the place/route jobs run before routing — pad/copper
    clearance, via keep-outs, courtyard overlap, outline containment),
    and the LAST persisted full geometric run (the last recorded
    ``op='check'`` numbers over routed copper — a run this job does not re-create, named
    by run_id so the answer quotes its freshness). A machinery gap is
    itself evidence: "not checked" is a sayable answer, a silent empty
    list is not."""
    notes: list[str] = []
    findings: list[Finding] = []
    if inp is None:
        notes.append("no board yet — DRC has nothing to check")
    elif inp["capability"] is None:
        notes.append(
            "no fab capability row for this stackup — placement DRC was "
            "not runnable; clearance answers are unchecked"
        )
    else:
        try:
            for f in pcb_session.placement_drc_findings(
                inp["ir"],
                capability=inp["capability"],
                footprints=inp["footprints"],
                fixed_copper=inp["fixed_copper"],
                outline=inp["outline"],
            ):
                findings.append(
                    {
                        "rule": f.rule,
                        "severity": f.severity,
                        "where": f.where,
                        "detail": f.detail,
                        "objects": [dict(o) for o in f.objects],
                        "margin_mm": f.margin_mm,
                        "source": "placement-drc",
                    }
                )
        except Exception as exc:
            notes.append(
                f"the placement DRC run failed ({exc!r}) — treat clearance "
                "answers as unchecked, not clean"
            )
    run_id, rows = store.pcb_drc_findings_latest(ref_id)
    if store.pcb_drc_run_stale(ref_id, run_id):
        # gr492096: the board changed since that run — quoting it would
        # answer about a design that no longer exists.
        notes.append(
            f"the last full DRC run ({(run_id or '?')[:12]}) is stale, "
            "re-check: the board changed since it was recorded, so its "
            "findings are not quoted"
        )
        rows = []
    if rows:
        run_tag = (run_id or "?")[:12]
        for r in rows:
            findings.append(
                {
                    "rule": r["rule"],
                    "severity": r["severity"],
                    "where": r.get("location") or "",
                    "detail": r.get("detail") or "",
                    "objects": list(r.get("objects") or []),
                    "margin_mm": r.get("margin_mm"),
                    "source": f"full-drc {run_tag}",
                }
            )
        notes.append(
            f"the last full geometric DRC run ({run_tag}) is quoted "
            "below as full-drc — routed-copper findings as of that run; "
            "placement-drc is the fresh pass"
        )
    return notes, findings


def _word(needle: str, text: str) -> bool:
    return re.search(r"(?<![\w-])" + re.escape(needle) + r"(?![\w-])", text) is not None


#: ``feature:`` ftype -> finding-vocabulary needles. The checks don't name
#: the feature rows they concern (a ``board_edge_clearance`` finding never
#: says "outline"), so the match is keyword-based: over-inclusive is fine
#: (evidence, not a verdict), under-inclusive would under-report.
_FEATURE_NEEDLES: dict[str, tuple[str, ...]] = {
    "outline": ("outline", "edge"),
    "mounting_hole": ("hole", "npth", "drill"),
    "fiducial": ("fiducial",),
    "testpoint": ("testpoint",),
    "keepout": ("keepout",),
}


def _finding_touches(f: Finding, handle: str) -> bool:
    """Does this finding concern ``handle``? Structured fields first
    (refdes/pin/net/object coordinates), the ``where``/``detail`` text as
    fallback — over-inclusive is fine (it is context, not a verdict),
    under-inclusive would under-report what the machinery said."""
    objects = f.get("objects") or []
    text = f"{f.get('rule') or ''} {f.get('where') or ''} {f.get('detail') or ''}"
    if handle.startswith("net:"):
        net = handle[4:]
        return any(str(o.get("net")) == net for o in objects) or _word(net, text)
    if handle.startswith("feature:"):
        needles = _FEATURE_NEEDLES.get(handle[8:], (handle[8:],))
        low = text.lower()
        return any(n in low for n in needles)
    if handle.startswith("via:"):
        parts = handle.split(":")
        if len(parts) != 3:
            return False
        try:
            x, y = float(parts[1]), float(parts[2])
        except ValueError:
            return False
        return any(
            o.get("x") is not None
            and o.get("y") is not None
            and abs(float(o["x"]) - x) < 0.01
            and abs(float(o["y"]) - y) < 0.01
            for o in objects
        )
    if handle.startswith("silk:"):
        refdes = handle.rsplit(":", 1)[-1]
        return any(str(o.get("refdes")) == refdes for o in objects) or _word(
            refdes, text
        )
    if handle.startswith(("outline:", "fiducial:")):
        # The selectables' segment/ordinal keys mean the same ftype — same
        # needle vocabulary as the feature: handle.
        kind = handle.split(":", 1)[0]
        needles = _FEATURE_NEEDLES.get(kind, (kind,))
        low = text.lower()
        return any(n in low for n in needles)
    refdes, dot, pin = handle.partition(".")
    for o in objects:
        if str(o.get("refdes")) == refdes or str(o.get("component")) == refdes:
            if not dot or str(o.get("pin")) == pin:
                return True
    return _word(handle, text)


def _evidence(
    about: list[str],
    resolved: list[argue.Resolved],
    findings: list[Finding],
    graph: dict[str, Any],
    verdicts: list[dict[str, Any]],
    machinery_notes: list[str],
) -> list[str]:
    """The machinery's numbers for one question — what (b) answers with
    and what (c) is honestly bounded by. DRC findings touching the named
    handles (every error-severity finding when the argument names nothing
    — a whole-design "is this clean?" deserves the error list), distances
    between the parts it names, and the measure verdicts over them."""
    out: list[str] = list(machinery_notes)
    if about:
        touched = [f for f in findings if any(_finding_touches(f, h) for h in about)]
    else:
        touched = [f for f in findings if f["severity"] == "error"]
    for f in touched[:_MAX_DRC_LINES]:
        margin = (
            f" (margin {f['margin_mm']:.3f}mm)"
            if f.get("margin_mm") is not None
            else ""
        )
        out.append(
            f"{f['source']}[{f['severity']}] {f['rule']}: "
            f"{f.get('detail') or ''} — {f.get('where') or ''}{margin}"
        )
    if len(touched) > _MAX_DRC_LINES:
        out.append(f"(…and {len(touched) - _MAX_DRC_LINES} more drc findings)")

    parts = [r.handle for r in resolved if r.kind == "part"]
    for a, b in combinations(sorted(set(parts))[:8], 2):
        try:
            gap = float(pcb_eyes.proximity(graph, a, b)["gap_mm"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append(f"part-pair distance {a}<->{b}: {gap:.3f}mm (centroid)")

    named = {r.handle for r in resolved}
    for v in verdicts:
        over = str(v.get("over") or "")
        if about and over and not any(h in over for h in named):
            continue
        if about and not over:
            continue
        verdict = v.get("verdict")
        if verdict in (None, "—"):
            continue
        value = v.get("value")
        val = f"={value}" if value is not None else ""
        goal = v.get("goal")
        out.append(
            f"measure {v.get('metric')} over {over or 'design'}: {verdict} "
            f"(value {val}, goal {goal})"
            + (f" — {v['reason']}" if v.get("reason") else "")
        )
    return out


def question_evidence(store: JobEdit, ref, question):
    pcb_ref_id = ref.id
    slug = ref.slug
    design = store.pcb_load(pcb_ref_id)
    # The effective netlist (Slice 7): the latest resolved snapshot
    # over the authored graph, as every pcb reader builds from.
    graph = pcb_resolved.apply(
        store.pcb_graph(pcb_ref_id),
        store.pcb_netlist_snapshot_latest(pcb_ref_id),
    )

    notes = [
        NoteSpec(
            name=str(r["name"]),
            kind=str(r["kind"]),
            body=str(r["body"]),
            re=r["re"],
            about=list(r["about"]),
            origin=str(r["origin"]),
            created_at=r["created_at"],
        )
        for r in store.pcb_notes_list(pcb_ref_id)
    ]
    questions = open_questions(notes)
    q = next((q for q in questions if q.name == question), None)
    if q is None:
        raise BadInput(f"{slug} has no open question named {question!r}")
    inp = _board_inputs(store, pcb_ref_id, design, graph)
    pending = [*q.about, *argue.candidates(q.body)]
    objects = (
        _catalogue(store, pcb_ref_id, slug, design, inp)
        if any(argue.is_object_handle(h) for h in pending)
        else None
    )

    machinery_notes, findings = _machinery(store, pcb_ref_id, inp)
    measures = store.pcb_measures_list(pcb_ref_id)
    verdicts = pcb_eyes.evaluate_measures(
        graph,
        measures,
        store.pcb_features_list(pcb_ref_id),
        pin_points=pcb_check_run.measure_pin_points(store, pcb_ref_id, graph, measures),
    )
    vitals = argue.vitals(store, pcb_ref_id)

    about = list(q.about) + [
        h
        for h in argue.handles_in(q.body, store, pcb_ref_id, objects)
        if h not in q.about
    ]
    resolved, unknown = argue.resolve(store, pcb_ref_id, about, objects)
    evidence = _evidence(about, resolved, findings, graph, verdicts, machinery_notes)
    if unknown:
        evidence.append("Unresolved handles: " + ", ".join(unknown))
    return argue.act_prompt(
        title=ref.title,
        text=q.body,
        resolved=resolved,
        vitals=vitals,
        evidence=evidence,
    )
