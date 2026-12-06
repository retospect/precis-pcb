"""The pcb design-chat panel's web glue around
:mod:`precis_pcb.web.design_turn`.

A copy of the core's ``precis_web.design_chat`` bound to this package's turn
engine: the core's module calls the core's engine, which serves ``structure``
only since the pcb kind left. The panel template (``_design_chat.html.j2``)
is the core's and is shared; :func:`panel_context` builds its context.

Two POSTs, registered in :mod:`precis_pcb.web.routes`:

* ``POST /pcb/{slug}/chat``: form ``message`` (required) + ``context`` (the
  shown view and selection, JSON); runs :func:`design_turn.run_turn` off the
  event loop and 303s back to the page with the outcome in the query string
  (:func:`redirect_after`): ``?turn=N`` for every turn the model answered
  (proposal, rejected or no-op; the panel highlights block N and its outcome
  badge carries the verdict), ``?chat_error=…`` only when no block exists
  (the model call itself failed). ``?rev=N`` naming a past revision is
  refused: a turn edits the CURRENT design, never the one on screen.
* ``POST /pcb/{slug}/chat/apply``: form ``turn`` (the proposing handle) +
  ``shown`` (the snapshot on screen); :func:`design_turn.apply_proposal`.

No session state: everything is re-read from the store on each GET, so a
reload after the redirect shows exactly what was written.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import Request
from fastapi.responses import RedirectResponse

from precis.design import history as design_history
from precis.dispatch import Hub
from precis_pcb.design_web import PageEdit
from precis_pcb.web import design_turn
from precis_pcb.web.design_turn import DesignKind, TranscriptTurn, TurnResult
from precis_web.deps import get_runtime, get_store, templates
from precis_web.timefmt import ago as _ago

#: A flashed error/note is a URL query value — cap it so a validator
#: message that lists a whole roster can't make an unusable URL.
_FLASH_MAX = 600

_HANDLE_SPLIT = re.compile(r"[,\s]+")


def hub_for(request: Request, *, host=None, slug=None) -> Hub:
    """The app's :class:`Hub` — the runtime's when it has one (the served
    app, ``runtime_with_store`` in tests), else a bare store-backed hub
    (the web fakes' runtime has none)."""
    if host is not None:
        return Hub(store=PageEdit.open(host, get_store(request), slug))
    runtime = get_runtime(request)
    hub = getattr(runtime, "hub", None)
    if isinstance(hub, Hub):
        return hub
    return Hub(store=get_store(request))


def chat_error(
    request: Request, *, kind: DesignKind, slug: str, detail: str, status: int
) -> Any:
    """The chat POSTs' non-redirect error response."""
    return templates.TemplateResponse(
        request,
        "error.html.j2",
        {"title": f"{kind} {slug!r}: design chat", "detail": detail, "status": status},
        status_code=status,
    )


def parse_handles(raw: str) -> list[str]:
    """``"@fork, #12 aPd1"`` → ``["fork", "#12", "aPd1"]``: split on commas
    and whitespace, drop the ``@`` the textarea mention carries, dedupe
    keeping first-seen order."""
    out: list[str] = []
    for tok in _HANDLE_SPLIT.split(raw or ""):
        tok = tok.strip()
        if tok.startswith("@"):
            tok = tok[1:]
        if tok and tok not in out:
            out.append(tok)
    return out


def parse_ops_form(raw: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The Apply form's ``ops`` field: ``(ops, None)`` or ``(None, why)``."""
    try:
        parsed = json.loads(raw or "")
    except json.JSONDecodeError as exc:
        return None, f"ops is not JSON: {exc}"
    if not isinstance(parsed, list) or not all(
        isinstance(op, dict) and isinstance(op.get("op"), str) for op in parsed
    ):
        return None, 'ops must be a JSON list of {"op": ...} objects'
    return parsed, None


def page_url(kind: DesignKind, slug: str) -> str:
    return f"/{kind}/{quote(slug, safe='')}"


def redirect_flash(
    kind: DesignKind,
    slug: str,
    *,
    turn: str | None = None,
    error: str | None = None,
    note: str | None = None,
) -> RedirectResponse:
    """303 back to the design page, anchored on the panel, with at most one
    of ``turn`` (a transcript handle — the panel highlights its block),
    ``error`` or ``note`` in the query string (module docstring)."""
    params: dict[str, str] = {}
    if turn is not None:
        params["turn"] = turn.rsplit("~", 1)[-1]
    elif error:
        params["chat_error"] = error[:_FLASH_MAX]
    elif note:
        params["chat_note"] = note[:_FLASH_MAX]
    url = page_url(kind, slug)
    if params:
        url += "?" + urlencode(params)
    return RedirectResponse(url=url + "#design-chat", status_code=303)


def redirect_after(kind: DesignKind, slug: str, result: TurnResult) -> RedirectResponse:
    """The redirect after :func:`design_turn.run_turn`: a transcript block
    exists (applied, proposal, rejected, no-op — the badge carries the
    verdict) → ``turn``; a model-call failure → ``error``; a result with
    neither → ``note`` (no longer produced by ``run_turn``)."""
    if result.turn is not None:
        return redirect_flash(kind, slug, turn=result.turn)
    if result.error is not None:
        return redirect_flash(kind, slug, error=result.error)
    return redirect_flash(kind, slug, note=result.rationale or None)


def redirect_after_apply(
    kind: DesignKind, slug: str, result: TurnResult
) -> RedirectResponse:
    """After :func:`design_turn.apply_proposal`: the new revision's turn on
    success (the transcript block already exists), else the error."""
    if result.applied:
        return redirect_flash(kind, slug, turn=result.turn)
    return redirect_flash(kind, slug, error=result.error or "apply failed")


# ── panel context ──────────────────────────────────────────────────────


def _op_rows(kind: DesignKind, ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": str(op.get("op", "?")),
            "json": json.dumps(op, sort_keys=True),
            # The shared template reads ``atoms`` (a structure op's hover
            # targets); a pcb op has none.
            "atoms": "",
        }
        for op in ops
    ]


def _turn_row(
    kind: DesignKind, t: TranscriptTurn, applied: dict[str, int]
) -> dict[str, Any]:
    """``applied`` maps a turn handle to the revision that carries it — a
    proposal the human applied shows its revision link even though its
    transcript block (written at propose time) says "proposal"."""
    return {
        "ord": t.ord,
        "handle": t.handle,
        "message": t.message,
        "handles": t.handles,
        "rationale": t.rationale,
        "ops": _op_rows(kind, t.ops),
        "outcome": t.outcome,
        "revision": t.revision if t.revision is not None else applied.get(t.handle),
        "proposal": t.proposal,
        "valid": t.valid,
        "error": t.error,
        "rejected": t.rejected,
        "noop": t.noop,
        "repair": t.repair,
        "created": _ago(t.created_at) if t.created_at else None,
    }


def panel_context(
    request: Request,
    *,
    kind: DesignKind,
    slug: str,
    read_only: bool,
    store: Any = None,
    rev_qs: str = "",
    conn: Any = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Everything ``_design_chat.html.j2`` renders. On a past revision
    (``read_only``) the transcript is not read at all — the panel is one
    line pointing at the current revision."""
    if store is None:
        store = get_store(request)
    q = request.query_params
    base = page_url(kind, slug)
    ctx: dict[str, Any] = {
        "kind": kind,
        "slug": slug,
        "read_only": read_only,
        "conv_slug": design_turn.conv_slug(slug, kind=kind),
        "chat_url": f"{base}/chat{rev_qs}",
        "chat_apply_url": f"{base}/chat/apply",
        "chat_error": (q.get("chat_error") or "")[:_FLASH_MAX],
        "chat_note": (q.get("chat_note") or "")[:_FLASH_MAX],
        "chat_turn": _int_or_none(q.get("turn")),
        "turns": [],
        "pending": None,
        "context": context,
    }
    if read_only:
        return ctx
    turns = design_turn.transcript(store, slug, kind=kind, conn=conn)
    applied = _applied_turns(store, kind, slug, conn=conn)
    ctx["turns"] = [_turn_row(kind, t, applied) for t in turns]
    pending = design_turn.pending_proposal(
        store, kind=kind, slug=slug, turns=turns, conn=conn
    )
    if pending is not None:
        ctx["pending"] = {
            **_turn_row(kind, pending, applied),
            # The Apply form posts the ops back verbatim — the route re-gates
            # them against the roster before anything is written.
            "ops_json": json.dumps(pending.ops),
        }
    return ctx


def _applied_turns(
    store: Any, kind: DesignKind, slug: str, *, conn: Any = None
) -> dict[str, int]:
    """``{turn handle: rev}`` over the design's revision rows."""
    page = store if isinstance(store, PageEdit) else None
    if page is not None:
        return page.applied_turns()
    ref = (
        store.get_ref(kind=kind, id=slug, conn=conn)
        if conn is not None
        else store.get_ref(kind=kind, id=slug)
    )
    if ref is None:
        return {}
    return {
        r.turn: r.rev
        for r in design_history.list_revisions(store, ref.id, conn=conn)
        if r.turn
    }


def _int_or_none(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


__all__ = [
    "chat_error",
    "hub_for",
    "page_url",
    "panel_context",
    "parse_handles",
    "parse_ops_form",
    "redirect_after",
    "redirect_after_apply",
    "redirect_flash",
]
