"""Argue with a pcb design: handle grammar, evidence and notes.

me690151 (Reto, 2026-09-15): one text box
on the board page accumulates *handles* as the user clicks the render —
"this pad, not that one" typed in the user's own sentence order, in a
form an agent resolves without guessing. This module is the kind-side
half: what a handle is, how it resolves against the stored board, and
how a coordinator reads the evidence for a question. The web route
(:mod:`precis_pcb.web.routes`) and the fab renderer
(:func:`precis_pcb.gerber_view.render_fab_svg`, which stamps the same
grammar onto its elements as ``data-handle``) both lean on it.

**Grammar — one notation, no synonyms.** ``U_TEMP`` is
``pcb_instances.refdes``; ``U_TEMP.3`` / ``ARR1.R3C4`` is refdes + pin
(a generated array cell is an ordinary ``refdes.pin`` row — no separate
notation); ``net:HV_RAIL`` is ``pcb_nets.name``; ``feature:outline`` is
a ``pcb_features.ftype``. A via, silkscreen label, outline segment or
fiducial has no database name; its handle is the board viewer's selection
key verbatim (``via:<x>:<y>``, ``silk:<layer>:<role>:<refdes>``,
``outline:<index>``, ``fiducial:<ordinal>`` — :mod:`precis_pcb.selectables`)
and resolves against the live selection catalogue the caller passes as
``objects``. :data:`HANDLE_RE` is the tokenizer that picks
candidate handles out of free text; :func:`resolve` decides which of
them name something on the board. The rule the two sides share: a token
that resolves is a handle, a token that doesn't is just a word ("DRC",
"the") — so ``about`` never carries prose, and a refdes typed by hand
counts the same as one clicked in.

**Submit-time vs read-time.** Handles the *client* says were clicked
(``handles=[...]`` on the POST) must all resolve — a stale click is
answered with the list of valid handles, not stored. Once stored, a
note's ``about`` is name-keyed text resolved at read time, se_notes'
rule: a part retired after the argument reads as a dangling-anchor
report, never an error (:func:`dangling`).

The coordinator reads the resolved evidence and returns an answer note.
"""

from __future__ import annotations

import collections
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from precis.errors import BadInput
from precis_pcb.handles import net_handle as net_handle
from precis_pcb.handles import pad_handle as pad_handle

#: Candidate-handle tokenizer. Prefixed forms take everything up to
#: whitespace (net names carry ``/``, ``+``, ``-``); bare forms are an
#: identifier with an optional ``.pin`` suffix.
HANDLE_RE = re.compile(
    r"(?<![\w.:])(?:(?:via|silk|outline|fiducial):\S+|net:\S+|feature:[A-Za-z_]+|[A-Za-z_][\w-]*(?:\.[\w-]+)?)"
)

#: Selection-catalogue key prefixes that double as handles (no database name).
OBJECT_PREFIXES = ("via", "silk", "outline", "fiducial")

#: Valid ``feature:`` suffixes — ``pcb_features.ftype``'s vocabulary.
FEATURE_TYPES = ("mounting_hole", "fiducial", "testpoint", "keepout", "outline")


@dataclass
class Resolved:
    """One handle's resolution: ``kind`` ∈ part | pin | net | feature, and
    the context the model gets for it."""

    handle: str
    kind: str
    context: dict[str, Any] = field(default_factory=dict)


def feature_handle(ftype: str) -> str:
    return f"feature:{ftype}"


def is_object_handle(h: str) -> bool:
    # A selectable board object's handle is its catalogue key, verbatim.
    return h.partition(":")[0] in OBJECT_PREFIXES and ":" in h


def display_handle(h: str) -> str:
    """The user-facing spelling of ``h`` (workbench spec, Reto 2026-10-18):
    objects that exist only in the layout — vias, silkscreen, outline
    segments, fiducials — carry an ``L:`` prefix with spaces for colons
    (``via:1.5:2.0`` -> ``L:via 1.5 2.0``); parts, pins and nets keep their
    grammar (``U1``, ``U1.3``, ``net:GND``). The server mirror of
    ``displayOf`` in ``static/pcb-argue.js`` so the notes ledger shows the
    same spelling as the chat chips. Stored anchors stay the raw key."""
    if is_object_handle(h):
        return "L:" + h.replace(":", " ")
    return h


def candidates(text: str) -> list[str]:
    """Every token in ``text`` that *could* be a handle, in order, deduped.
    Trailing sentence punctuation is not part of a handle."""
    out: list[str] = []
    for tok in HANDLE_RE.findall(text):
        tok = tok.rstrip(".,;:!?)")
        if tok and tok not in out:
            out.append(tok)
    return out


def classify(handle: str, valid: dict[str, Any]) -> str | None:
    """``part`` | ``pin`` | ``net`` | ``feature`` | ``object`` for a handle that names
    something in ``valid`` (:meth:`Store.pcb_handles`'s shape), else
    ``None``."""
    if is_object_handle(handle):
        return "object" if handle in (valid.get("objects") or {}) else None
    if handle.startswith("net:"):
        return "net" if handle[4:] in valid["nets"] else None
    if handle.startswith("feature:"):
        return "feature" if handle[8:] in valid["features"] else None
    if handle in valid["parts"]:
        return "part"
    refdes, dot, pin = handle.partition(".")
    if dot and pin in valid["pins"].get(refdes, ()):
        return "pin"
    return None


def all_handles(valid: dict[str, Any]) -> dict[str, list[str]]:
    """The full valid-handle roster, by class — what a rejected submit is
    answered with."""
    out = {
        "parts": list(valid["parts"]),
        "pins": [pad_handle(r, p) for r, pins in valid["pins"].items() for p in pins],
        "nets": [net_handle(n) for n in valid["nets"]],
        "features": [feature_handle(f) for f in valid["features"]],
    }
    if valid.get("objects"):
        out["objects"] = sorted(valid["objects"])
    return out


def resolve(
    store: Any,
    ref_id: int,
    handles: list[str],
    objects: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[Resolved], list[str]]:
    """``(resolved, unknown)`` for ``handles`` against the live board.
    ``objects`` is the selection catalogue (key -> identity) that object
    handles resolve against; without it they are unknown.
    Each resolved entry carries the context :func:`ask` quotes to the
    model; ``unknown`` keeps the caller's order."""
    valid = store.pcb_handles(ref_id)
    if objects is not None:
        valid["objects"] = objects
    resolved: list[Resolved] = []
    unknown: list[str] = []
    for h in handles:
        kind = classify(h, valid)
        if kind is None:
            unknown.append(h)
        elif kind == "object":
            resolved.append(Resolved(h, kind, dict(valid["objects"][h])))
        elif kind == "part":
            resolved.append(Resolved(h, kind, _part_context(store, ref_id, h)))
        elif kind == "pin":
            refdes, _, pin = h.partition(".")
            resolved.append(Resolved(h, kind, _pin_context(store, ref_id, refdes, pin)))
        elif kind == "net":
            resolved.append(
                Resolved(h, kind, store.pcb_net_members(ref_id, h[4:]) or {})
            )
        else:
            resolved.append(
                Resolved(
                    h,
                    kind,
                    {"ftype": h[8:], "rows": store.pcb_features_of_type(ref_id, h[8:])},
                )
            )
    return resolved, unknown


def handles_in(
    text: str,
    store: Any,
    ref_id: int,
    objects: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """The handles ``text`` names: every candidate token that resolves.
    Unresolvable tokens are prose and silently dropped."""
    valid = store.pcb_handles(ref_id)
    if objects is not None:
        valid["objects"] = objects
    return [h for h in candidates(text) if classify(h, valid) is not None]


def dangling(about: list[str], valid: dict[str, Any]) -> list[str]:
    """The anchors of a stored note that no longer resolve — the read-time
    report (never an error) for a part retired after the argument."""
    return [h for h in about if classify(h, valid) is None]


def _part_context(store: Any, ref_id: int, refdes: str) -> dict[str, Any]:
    design = store.pcb_load(ref_id)
    inst: dict[str, Any] = next(
        (i for i in design["instances"] if i["refdes"] == refdes), {}
    )
    hop = store.pcb_instance_neighbors(ref_id, refdes) or {}
    return {
        "instance": {
            k: inst.get(k)
            for k in ("label", "footprint", "layer", "x", "y", "rot", "roles", "note")
        },
        "pins": hop.get("pins", []),
    }


def _pin_context(store: Any, ref_id: int, refdes: str, pin: str) -> dict[str, Any]:
    hop = store.pcb_instance_neighbors(ref_id, refdes) or {}
    row: dict[str, Any] = next((p for p in hop.get("pins", []) if p["pin"] == pin), {})
    return {"refdes": refdes, "pin": row}


def vitals(store: Any, ref_id: int) -> dict[str, Any]:
    """The numbers a reader wants above the pictures: part/net counts,
    route status, and the latest persisted DRC error tally."""
    design = store.pcb_load(ref_id)
    run_id, findings = store.pcb_drc_findings_latest(ref_id)
    drc = collections.Counter(
        str(f["rule"]) for f in findings if f["severity"] == "error"
    )
    # gr492096: a run older than the board's last edit is no tally at all
    # — an empty one would read as clean.
    stale = store.pcb_drc_run_stale(ref_id, run_id)
    return {
        "n_parts": len(design["instances"]),
        "n_nets": len(design["nets"]),
        "route_status": design.get("route_status") or {},
        "drc": "stale, re-check" if stale else dict(sorted(drc.items())),
    }


_ACT_PROMPT = """\
You are acting on a printed-circuit-board design named {title!r}: a human \
left arguments on it (naming parts, pads and nets by HANDLE — REFDES (a \
part), REFDES.PIN (one pad), net:NAME (a net), feature:TYPE (board \
features), and the board viewer's selection keys for objects with no \
name: via:X:Y (a VIA), silk:LAYER:ROLE:REFDES (a SILK label), outline:N \
(an OUTLINE segment), fiducial:N (a FIDUCIAL)). This argument was recorded \
verbatim as a question; your reply is stored as the answer note anchored \
to the same handles — write it for the human who reads the ledger.

Playbook — classify the argument, then answer its own kind:

(a) CHANGE REQUEST -> say concretely what should change (which handle, \
what edit) and what it would affect. You change nothing yourself: the \
answer is stored origin='proposed' for a human to accept.
(b) INTERFERENCE / GEOMETRY CONCERN -> answer from the machinery's \
numbers below (a FRESH placement-DRC pass over the board as it stands \
now — placement-drc lines — plus the last full geometric run's \
routed-copper numbers where one exists — full-drc lines — plus authored \
measures and part-pair distances). Quote the number, never approximate \
one.
(c) VERIFICATION QUESTION -> answer from the evidence; when the \
question exceeds what the machinery checked or the context shows, say \
so plainly and name the backlog item it waits on — never a \
confabulated yes.

Design vitals:
{vitals}

Handles and their context:
{context}

Machinery evidence for these handles:
{evidence}

The argument:
{text}

Answer in plain prose, at most 200 words, naming handles exactly as \
given. If the evidence section is thin for this argument, say what was \
not checked rather than guessing.
"""


def act_prompt(
    *,
    title: str,
    text: str,
    resolved: list[Resolved],
    vitals: dict[str, Any],
    evidence: list[str],
) -> str:
    ctx = (
        "\n".join(f"- {r.handle} ({r.kind}): {r.context!r}" for r in resolved)
        or "- (none — a whole-design argument)"
    )
    vit = "\n".join(f"- {k}: {v!r}" for k, v in vitals.items()) or "- (none)"
    ev = (
        "\n".join(f"- {e}" for e in evidence)
        or "- (no machinery covered these handles — say so, do not guess)"
    )
    return _ACT_PROMPT.format(
        title=title, vitals=vit, context=ctx, evidence=ev, text=text
    )


def note_name(kind: str, text: str, taken: set[str]) -> str:
    """A short, unique, readable ledger name: ``q-``/``a-``/``d-`` prefix
    + the first few words, deduped with a numeric suffix (the se web
    route's convention)."""
    words = re.findall(r"[a-z0-9]+", text.lower())[:4]
    base = f"{kind[0]}-{'-'.join(words) or 'note'}"
    name, n = base, 2
    while name in taken:
        name = f"{base}-{n}"
        n += 1
    return name


__all__ = [
    "FEATURE_TYPES",
    "HANDLE_RE",
    "OBJECT_PREFIXES",
    "Resolved",
    "act_prompt",
    "all_handles",
    "append_note",
    "candidates",
    "classify",
    "dangling",
    "display_handle",
    "feature_handle",
    "handles_in",
    "is_object_handle",
    "net_handle",
    "note_name",
    "pad_handle",
    "resolve",
    "vitals",
]


def append_note(store, args):
    kind = args.get("kind")
    body = args.get("body")
    about = args.get("about", [])
    reply_to = args.get("re")
    if kind not in ("question", "answer"):
        raise BadInput("note kind must be 'question' or 'answer'")
    if not isinstance(body, str) or not body.strip():
        raise BadInput("note body must be nonempty text")
    if not isinstance(about, list) or not all(isinstance(h, str) for h in about):
        raise BadInput("note about must be a list of handles")
    if reply_to is not None and not isinstance(reply_to, str):
        raise BadInput("note re must be a note name")
    name = note_name(kind, body, {row["name"] for row in store.design.notes})
    store.design.notes.append(
        dict(
            name=name,
            kind=kind,
            body=body,
            re=reply_to,
            about=about,
            origin="proposed" if kind == "answer" else "user",
            at=datetime.now(UTC).isoformat(),
        )
    )
    return name
