"""The pcb chat turn engine: one tool-less chat turn against a ``pcb`` design.

Pure library, no routes: ``POST /pcb/{slug}/chat`` calls :func:`run_turn`
(under ``asyncio.to_thread``) and renders the :class:`TurnResult`; the human
Apply button on a proposal calls :func:`apply_proposal`. The prompt carries a
text **digest** of the design (:func:`build_digest`) plus the exact instance
and snapshot the page showed; the model returns
``{"ops": [...], "rationale": "..."}`` and nothing else, and every op is
vetted before anything is dry-run or written. The model never holds a tool:
``LlmRequest(tools_needed=False)``, no MCP config, so a reply that *narrates*
a ``put(...)`` is prose that fails to parse, never a write.

**Where this came from.** Until the pcb kind left precis-mcp, one module
(``precis_web.design_turn``) drove the ``se``, ``structure`` and ``pcb``
chats. The core kept the ``structure`` half; this is the ``pcb`` half, with
the other two kinds' branches cut. The shared panel template
(``_design_chat.html.j2``) stays in the core and renders the
:class:`TranscriptTurn` rows of either engine; :mod:`precis_pcb.web.design_chat`
is the web glue bound to this module.

**Every pcb op is a proposal.** The roster is one op, ``move``
(:func:`precis_pcb.web.pcb_design.vet_move`). A valid reply is dry-run
(:func:`precis_pcb.web.pcb_design.dry_run`) and stored as a proposal; nothing
is written to the design. The human's Apply
(:func:`precis_pcb.web.pcb_design.apply_proposal`) runs under the bounded pcb
cache/row guard and commits history and consumption atomically. Apply accepts
only the stored proposal: ops passed in are refused.

**Rejection is whole-turn, with one repair round.** An unknown op, a reply
with no JSON object, or a dry run that fails: the validator's message is fed
back to the model ONCE (:func:`build_repair_prompt`) and the second reply is
vetted from scratch. A parse or roster failure is recorded as ``rejected``; a
failed dry run stays an INVALID proposal (Apply re-vets). A transport failure
on the repair call keeps the first verdict and says so in the ``repair`` note.

**Transcript.** One ``conv`` ref per design, slug :func:`conv_slug`
(``pcb-design-chat-<slug>``), linked ``related-to`` the design. The fixed
prefix cannot collide with the core's ``design-chat-<slug>`` of another kind.
One block per turn the model answered: applied, proposal, **rejected** and
**no-op** ("cannot be expressed as ops") alike; only a model transport failure
writes nothing. The turn handle is ``<conv-slug>~<block ordinal>``, the
ordinal being the one the serialized append allocated. Typed reads, append and
Apply check the live numeric parent link and the ownership metadata. No model
call holds database locks.

The read side lives here too: :func:`transcript` parses the blocks back into
:class:`TranscriptTurn` rows for the chat panel, and :func:`pending_proposal`
is "the last turn was a proposal and no revision carries its handle yet", so
the panel's Apply button needs no session state, only the store.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from precis.design import history as design_history
from precis.dispatch import Hub
from precis.errors import BadInput, NotFound
from precis.handlers.conversation import ConversationHandler
from precis.utils.llm.json_reply import extract_json_object
from precis.utils.llm.router import LlmRequest, Tier, route
from precis_pcb.design_web import PageEdit
from precis_pcb.host import ask_model

log = logging.getLogger(__name__)

#: The one design kind this engine serves. The parameter stays on every
#: function so the call sites read the same as the core's engine.
DesignKind = Literal["pcb"]

#: ``prompt -> reply text``. The default is the router at ``Tier.BIG``
#: (:func:`_router_call`); tests inject a stub and never reach the router.
ModelCall = Callable[[str], str]


@dataclass(frozen=True)
class TurnResult:
    """What one turn did. ``applied``: ops were written as one revision
    (``revision`` = its number). ``proposal``: the ops await a human
    Apply (``valid`` = the dry run's verdict, its message in ``error``
    when ``False``). ``error`` with ``ops=[]``: the reply was rejected
    before any dry run. ``turn`` is the transcript block's handle when
    one was written (every turn the model answered)."""

    applied: bool
    ops: list[dict[str, Any]] = field(default_factory=list)
    rationale: str = ""
    proposal: list[dict[str, Any]] | None = None
    valid: bool | None = None
    error: str | None = None
    revision: int | None = None
    turn: str | None = None
    #: The first attempt's validator error when a repair round ran (the
    #: second reply is what ``ops``/``error`` describe).
    repair: str | None = None


def conv_slug(slug: str, *, kind: DesignKind = "pcb") -> str:
    """The design's transcript ref slug: one ``conv`` per design."""
    # No slug suffix can turn the core's fixed ``design-chat-`` prefix into
    # ``pcb-``, so the two namespaces never meet.
    return f"pcb-design-chat-{slug}"


def _owned_conv(
    store: Any,
    slug: str,
    kind: DesignKind = "pcb",
    *,
    conn: Any = None,
    reject: bool = False,
    allow_empty: bool = False,
    expected_ref_id: int | None = None,
) -> Any:
    """Narrow design-chat ownership, never a policy for generic conv puts.

    Typed reads require the numeric parent link and the ownership metadata.
    Append may initialize a metadata-owned empty conversation while holding
    its ordered parent locks.
    """
    page = store if isinstance(store, PageEdit) else None
    with (
        nullcontext(conn) if page or conn is not None else store.pool.connection() as c
    ):
        conv = store.get_ref(
            kind="conv", id=conv_slug(slug, kind=kind), include_deleted=True, conn=c
        )
        if conv is None:
            return None
        parent = store.get_ref(kind=kind, id=slug, conn=c)
        links = (
            page.related_targets(conv.id)
            if page
            else c.execute(
                "SELECT dst_ref_id FROM links WHERE src_ref_id=%s AND relation='related-to' "
                "ORDER BY dst_ref_id" + (" FOR UPDATE" if allow_empty else ""),
                (conv.id,),
            ).fetchall()
        )
        meta = conv.meta or {}
        exact_meta = meta.get("design_kind") == kind and meta.get("design") == slug
        parent_ok = parent is not None and (
            expected_ref_id is None or parent.id == expected_ref_id
        )
        linked = parent_ok and links == [(parent.id,)]
        empty = (
            allow_empty
            and parent_ok
            and not links
            and exact_meta
            and not store.chunks.list_chunks_for_ref(conv.id, conn=c)
        )
        if conv.retired_at is None and ((linked and exact_meta) or empty):
            return conv
        if reject:
            raise BadInput("conversation ownership mismatch; reload the design")
        return None


# ── digest ─────────────────────────────────────────────────────────────


def _store_of(hub: Hub) -> Any:
    if hub.store is None:  # pragma: no cover - the web app always has one
        raise BadInput("design_turn: store required")
    return hub.store


def _design_ref(store: Any, kind: DesignKind, slug: str) -> Any:
    ref = store.get_ref(kind=kind, id=slug)
    if ref is None:
        raise NotFound(f"{kind} design {slug!r} not found")
    return ref


def op_vocabulary(kind: DesignKind = "pcb") -> str:
    """The op roster the model may draw from, with its apply class."""
    return "Explicit proposal/Apply only: move{refdes,x?:mm,y?:mm,rot?:degrees,fixed?:null|xy|rot|both}. Exactly one selected instance, no other keys or changes. Selections of a pad, via, silkscreen, outline segment, fiducial or net are discussion-only: ops must be empty."


def build_digest(
    hub: Hub,
    *,
    kind: DesignKind = "pcb",
    slug: str,
    context: dict[str, Any] | None = None,
) -> str:
    """The text the model acts on: the design as
    :func:`precis_pcb.web.pcb_design.digest` renders it for the shown view,
    plus the op vocabulary."""
    from precis_pcb.web.pcb_design import digest

    store = _store_of(hub)
    _design_ref(store, kind, slug)
    body = digest(store, slug, context=context)
    return (
        f"# Current design ({kind})\n{body}\n\n# Op vocabulary\n{op_vocabulary(kind)}"
    )


# ── prompt + reply ─────────────────────────────────────────────────────

# The wording is the one all three kinds shared before the split, kept
# verbatim so the pcb chat behaves as it did.
SYSTEM_PROMPT = (
    "You are the design partner in a molecule/mechanism workbench. You "
    "edit a design ONLY by returning typed ops from the listed vocabulary. "
    "You have no tools and cannot read or write anything yourself: a "
    'sentence like create {"path": "<kind>/put", "id": "<id>"} or create {"path": "<kind>/edit", "id": "<id>", "ops": [{"op": "<name>"}]} is not an action and will be '
    "rejected. Reply with ONE JSON object and nothing else:\n"
    '{"ops": [{"op": "<name>", ...}, ...], "rationale": "one or two '
    'sentences on what these ops do and why"}\n'
    "If the request cannot be expressed with the listed ops, reply "
    '{"ops": [], "rationale": "cannot be expressed as ops because ..."} '
    "— that is a valid, welcome answer. Never invent op names or keys, "
    "never pass raw coordinate tables; refer to blocks/atoms by the names "
    "and labels in the digest. Do not wrap the JSON in prose or markdown "
    "fences."
)


def build_prompt(
    digest: str, *, kind: DesignKind = "pcb", message: str, handles: list[str]
) -> str:
    """One prompt string (the ``claude_*`` transports take ``prompt``; the
    local transport turns it into a single user turn)."""
    clicked = ", ".join(h.strip() for h in handles if h.strip()) or "(none)"
    return (
        f"{SYSTEM_PROMPT}\n\n{digest}\n\n"
        f"# Clicked handles\n{clicked}\n\n"
        f"# Message\n{message.strip()}\n\n"
        "# Output contract\n"
        'ONE JSON object: {"ops": [...], "rationale": "..."} — ops only from '
        f"the {kind} vocabulary above."
    )


#: A rejected reply (and the validator error, which can echo model
#: text) is quoted back to the model at most this long.
_REPAIR_REPLY_MAX = 4000
_REPAIR_ERROR_MAX = 2000


def build_repair_prompt(prompt: str, *, reply: str, error: str) -> str:
    """The one repair round: the original prompt, the reply the validator
    refused, and its message verbatim. The model fixes exactly that or
    says why it cannot."""
    return (
        f"{prompt}\n\n# Your previous reply was rejected\n"
        f"{(reply or '').strip()[:_REPAIR_REPLY_MAX] or '(empty)'}\n\n"
        f"# Validator error\n{error[:_REPAIR_ERROR_MAX]}\n\n"
        "Fix exactly that and reply again with ONE JSON object under the same "
        'contract. If it cannot be fixed with the listed ops, reply {"ops": [], '
        '"rationale": "cannot be expressed as ops because ..."}.'
    )


def parse_reply(text: str) -> tuple[list[dict[str, Any]], str]:
    """``(ops, rationale)`` out of the model's reply. Tolerates a fence or
    surrounding prose (:func:`extract_json_object`). ``ValueError`` when no
    JSON object with an ``ops`` list is there (prose, a bare list, a
    ``put(...)`` narration)."""
    obj = extract_json_object(text or "")
    if obj is None:
        raise ValueError('the reply is not a JSON object {"ops": [...], ...}')
    ops = obj.get("ops")
    if not isinstance(ops, list):
        raise ValueError("the reply's JSON has no 'ops' list")
    for op in ops:
        if not isinstance(op, dict) or not isinstance(op.get("op"), str):
            raise ValueError(f"each op must be an object with an 'op' name: {op!r}")
    return ops, str(obj.get("rationale") or "").strip()


def roster(kind: DesignKind = "pcb") -> frozenset[str]:
    return frozenset({"move"})


def vet_ops(ops: list[dict[str, Any]], *, kind: DesignKind = "pcb") -> str | None:
    """The whole-turn gate. Returns the rejection message, or ``None``."""
    from precis_pcb.web.pcb_design import vet_move

    return vet_move(ops)


# ── transcript ─────────────────────────────────────────────────────────


def _write_transcript(
    hub: Hub,
    *,
    kind: DesignKind = "pcb",
    design_ref: Any,
    turn: str = "",
    message: str,
    handles: list[str],
    rationale: str,
    ops: list[dict[str, Any]],
    outcome: str,
    repair: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    """Append one block and return its handle. ``turn`` is ignored: the
    handle is the one the serialized append allocated."""
    from precis_pcb.web.pcb_design import capture_view, resolve_selection

    store = _store_of(hub)
    cslug = conv_slug(str(design_ref.slug), kind=kind)
    lines = [
        f"**user:** {message.strip()}",
        f"handles: {', '.join(h for h in handles if h.strip()) or '(none)'}",
        f"**model:** {rationale or '(no rationale)'}",
        f"ops: {json.dumps(ops)}",
    ]
    if repair is not None:
        lines.append(f"repair: {' '.join(repair.split())}")
    lines.append(f"outcome: {outcome}")
    body = "\n".join(lines)
    # The meta is what :func:`_parse_turn` reads back; the body text is
    # the human-readable rendering.
    meta: dict[str, Any] = {
        "design_kind": kind,
        "design": str(design_ref.slug),
        "message": message.strip(),
        "handles": [h.strip() for h in handles if h.strip()],
        "rationale": rationale,
        "ops": ops,
        "outcome": outcome,
        "context": context,
    }
    if repair is not None:
        meta["repair"] = repair
    # Shared append locks ordered design/conv refs; ownership, insertion and
    # the numeric parent link observe one connection. No model runs here.
    records = store.records if isinstance(store, PageEdit) else store
    with records.atomic() if isinstance(store, PageEdit) else records.tx() as conn:

        def validate(c: Any) -> None:
            _owned_conv(
                store,
                str(design_ref.slug),
                kind,
                conn=c,
                reject=True,
                allow_empty=True,
                expected_ref_id=design_ref.id,
            )
            if isinstance(page := store, PageEdit):
                page.require_current()
            resolve_selection(capture_view(store, design_ref, conn=c), context, store)

        conversation = ConversationHandler(
            hub=Hub(store=records) if isinstance(store, PageEdit) else hub
        )
        appended = conversation.append_turn(
            slug=cslug,
            body=body,
            author="design-chat",
            msg_id=None,
            title=f"design chat — {kind} {design_ref.slug}",
            meta=meta,
            ref_meta={"design_kind": kind, "design": str(design_ref.slug)},
            related_ref_id=design_ref.id,
            conn=conn,
            before_append=validate,
        )
        return appended.turn


@dataclass(frozen=True)
class TranscriptTurn:
    """One turn read back off the ``conv`` block :func:`_write_transcript`
    wrote. ``revision`` is set when the outcome was "applied as revision
    N"; ``proposal`` when the turn proposed ops for a human Apply
    (``valid``/``error`` = the dry run's verdict, as recorded);
    ``rejected`` when the validator refused the (repaired) reply
    (``error`` = its message); ``noop`` for a "cannot be expressed as
    ops" answer. ``repair`` is the first attempt's error when a repair
    round ran."""

    ord: int
    handle: str
    message: str
    handles: list[str]
    rationale: str
    ops: list[dict[str, Any]]
    outcome: str
    revision: int | None = None
    proposal: bool = False
    valid: bool | None = None
    error: str | None = None
    rejected: bool = False
    noop: bool = False
    repair: str | None = None
    created_at: datetime | None = None


#: The block layout :func:`_write_transcript` emits, in order. Message,
#: rationale and the (last) outcome may span lines (``re.S``); the
#: ``handles``/``ops``/``repair`` lines are single-line by construction.
_TRANSCRIPT_RE = re.compile(
    r"^\*\*user:\*\* (?P<message>.*?)\n"
    r"handles: (?P<handles>[^\n]*)\n"
    r"\*\*model:\*\* (?P<rationale>.*?)\n"
    r"ops: (?P<ops>[^\n]*)\n"
    r"(?:repair: (?P<repair>[^\n]*)\n)?"
    r"outcome: (?P<outcome>.*)$",
    re.S,
)
_APPLIED_RE = re.compile(r"^applied as revision (\d+)")
_PROPOSAL_RE = re.compile(
    r"^proposal \(\d+ op\(s\), (?:(valid)|INVALID: (.*))\)$", re.S
)
_REJECTED_PREFIX = "rejected: "
_NOOP_OUTCOME = "no-op (cannot be expressed as ops)"


def _classify(outcome: str) -> dict[str, Any]:
    """The typed fields an ``outcome:`` tag carries."""
    out: dict[str, Any] = {}
    if applied := _APPLIED_RE.match(outcome):
        out["revision"] = int(applied.group(1))
        out["valid"] = True
    elif prop := _PROPOSAL_RE.match(outcome):
        out["proposal"] = True
        out["valid"] = prop.group(1) is not None
        out["error"] = prop.group(2)
    elif outcome.startswith(_REJECTED_PREFIX):
        out["rejected"] = True
        out["valid"] = False
        out["error"] = outcome[len(_REJECTED_PREFIX) :]
    elif outcome == _NOOP_OUTCOME:
        out["noop"] = True
    return out


def _parse_turn(block: Any, cslug: str) -> TranscriptTurn:
    text = block.text or ""
    meta = block.meta or {}
    ops_meta = meta.get("ops")
    outcome_meta = meta.get("outcome")
    if isinstance(outcome_meta, str):
        # A block whose meta carries the fields: never parse the body,
        # whose model line may itself contain ``ops:``/``outcome:``-shaped
        # text (a rejected reply's raw prose).
        handles_meta = meta.get("handles")
        repair_meta = meta.get("repair")
        return TranscriptTurn(
            ord=int(block.ord),
            handle=f"{cslug}~{block.ord}",
            message=str(meta.get("message") or ""),
            handles=(
                [str(h) for h in handles_meta] if isinstance(handles_meta, list) else []
            ),
            rationale=str(meta.get("rationale") or ""),
            ops=list(ops_meta) if isinstance(ops_meta, list) else [],
            outcome=outcome_meta,
            repair=str(repair_meta) if isinstance(repair_meta, str) else None,
            created_at=getattr(block, "created_at", None),
            **_classify(outcome_meta),
        )
    m = _TRANSCRIPT_RE.match(text)
    if m is None:
        # Not a block this module wrote (someone appended by hand): show
        # it whole rather than drop it from the transcript.
        return TranscriptTurn(
            ord=int(block.ord),
            handle=f"{cslug}~{block.ord}",
            message=text,
            handles=[],
            rationale="",
            ops=list(ops_meta) if isinstance(ops_meta, list) else [],
            outcome="",
            created_at=getattr(block, "created_at", None),
        )
    ops: list[dict[str, Any]]
    if isinstance(ops_meta, list):
        ops = list(ops_meta)
    else:
        try:
            parsed = json.loads(m.group("ops"))
        except json.JSONDecodeError:
            parsed = []
        ops = parsed if isinstance(parsed, list) else []
    handles_raw = m.group("handles").strip()
    handles = (
        []
        if handles_raw == "(none)"
        else [h.strip() for h in handles_raw.split(",") if h.strip()]
    )
    rationale = m.group("rationale").strip()
    if rationale == "(no rationale)":
        rationale = ""
    outcome = m.group("outcome").strip()
    return TranscriptTurn(
        ord=int(block.ord),
        handle=f"{cslug}~{block.ord}",
        message=m.group("message").strip(),
        handles=handles,
        rationale=rationale,
        ops=ops,
        outcome=outcome,
        repair=m.group("repair"),
        created_at=getattr(block, "created_at", None),
        **_classify(outcome),
    )


def transcript(
    store: Any, slug: str, *, kind: DesignKind = "pcb", conn: Any = None
) -> list[TranscriptTurn]:
    """The design's chat so far, oldest first: every owned block of
    ``pcb-design-chat-<slug>`` parsed back; ``[]`` before the first turn."""
    cslug = conv_slug(slug, kind=kind)
    ref = _owned_conv(store, slug, kind, conn=conn)
    if ref is None:
        return []
    blocks = (
        store.chunks.list_chunks_for_ref(ref.id, conn=conn)
        if conn is not None
        else store.chunks.list_chunks_for_ref(ref.id)
    )
    return [
        _parse_turn(b, cslug)
        for b in blocks
        if (b.meta or {}).get("design_kind") == kind
        and (b.meta or {}).get("design") == slug
    ]


def pending_proposal(
    store: Any,
    *,
    kind: DesignKind = "pcb",
    slug: str,
    turns: list[TranscriptTurn] | None = None,
    conn: Any = None,
) -> TranscriptTurn | None:
    """The proposal awaiting a human Apply: the LAST turn that touched the
    design (rejected and no-op turns change nothing and are skipped), when
    it proposed ops and no change in the design's history carries
    its handle (Apply stamps the proposing ``turn`` onto the revision it
    writes). A later applied or proposing turn supersedes an unapplied
    one: only the newest is offered."""
    if _owned_conv(store, slug, kind, conn=conn) is None:
        return None
    rows = transcript(store, slug, kind=kind, conn=conn) if turns is None else turns
    last = next((t for t in reversed(rows) if not (t.rejected or t.noop)), None)
    if last is None or not last.proposal:
        return None
    ref = (
        store.get_ref(kind=kind, id=slug, conn=conn)
        if conn is not None
        else store.get_ref(kind=kind, id=slug)
    )
    if ref is None:
        return None
    page = store if isinstance(store, PageEdit) else None
    if page is not None:
        return None if last.handle in page.applied_turns() else last
    applied = {
        r.turn
        for r in design_history.list_revisions(store, ref.id, conn=conn)
        if r.turn
    }
    return None if last.handle in applied else last


# ── the turn ───────────────────────────────────────────────────────────


def _router_call(ref_id: int, models=None) -> ModelCall:
    """The default ``model_call``: one tool-less ``Tier.BIG`` route, spend
    attributed to the design. Raises on a transport error."""

    def call(prompt: str) -> str:
        fields = dict(
            tier=Tier.BIG,
            source="design-chat",
            ref_id=ref_id,
            prompt=prompt,
            tools_needed=False,
            mcp_config=None,
            disallowed_tools=("WebFetch", "WebSearch"),
            timeout_s=120.0,
        )
        res = (
            route(LlmRequest(**fields))
            if models is None
            else ask_model(models, **fields)
        )
        if res.error:
            raise RuntimeError(res.error)
        return res.text or ""

    return call


@dataclass(frozen=True)
class _Vetted:
    """One reply through parse → roster gate → dry run. ``error`` names
    the stage's message; ``stage`` is ``"reply"`` (parse/roster: the ops
    are unusable, ``ops=[]``) or ``"dry_run"`` (well-formed ops the design
    refused)."""

    ops: list[dict[str, Any]]
    rationale: str
    error: str | None = None
    stage: Literal["reply", "dry_run"] | None = None


def _vet_reply(hub: Hub, ref: Any, *, reply: str, context: Any) -> _Vetted:
    from precis_pcb.web.pcb_design import dry_run

    try:
        ops, rationale = parse_reply(reply)
    except ValueError as exc:
        # Keep what the model said (truncated) so the transcript shows
        # the prose that failed to parse.
        return _Vetted([], (reply or "").strip()[:500], str(exc), "reply")
    rejection = vet_ops(ops)
    if rejection is not None:
        return _Vetted([], rationale, rejection, "reply")
    if not ops:
        return _Vetted([], rationale)
    err = dry_run(hub, ref, context, ops)
    return _Vetted(ops, rationale, err, "dry_run" if err is not None else None)


def run_turn(
    hub: Hub,
    *,
    kind: DesignKind = "pcb",
    slug: str,
    message: str,
    handles: list[str] | None = None,
    model_call: ModelCall | None = None,
    context: dict[str, Any] | None = None,
) -> TurnResult:
    """One chat turn (module docstring for the policy). Never raises on a
    bad model reply: that is a :class:`TurnResult` with ``error``; a
    missing design or store does raise, and so does a conversation this
    design does not own."""
    from precis_pcb.web.pcb_design import view_context

    store = _store_of(hub)
    ref = _design_ref(store, kind, slug)
    _owned_conv(store, slug, kind, reject=True)
    context = view_context(store, slug, context)
    clicked = list(handles or [])
    prompt = build_prompt(
        build_digest(hub, kind=kind, slug=slug, context=context),
        kind=kind,
        message=message,
        handles=clicked,
    )
    prompt += "\n# Exact shown selection\n" + json.dumps(context, sort_keys=True)
    if model_call is None and isinstance(store, PageEdit):
        model_call = _router_call(ref.id, store.host.models)
    call = model_call or _router_call(ref.id)
    try:
        reply = call(prompt)
    except Exception as exc:
        return TurnResult(applied=False, error=f"model call failed: {exc}")
    vetted = _vet_reply(hub, ref, reply=reply, context=context)
    repair: str | None = None
    if vetted.error is not None:
        # The one repair round: same contract, the validator's message
        # quoted back. A transport failure here keeps the first verdict.
        repair = vetted.error
        try:
            reply = call(build_repair_prompt(prompt, reply=reply, error=repair))
        except Exception as exc:
            log.warning("design-chat repair call failed: %s", exc)
            repair = f"{repair} (repair call failed: {exc})"
        else:
            vetted = _vet_reply(hub, ref, reply=reply, context=context)
    ops, rationale = vetted.ops, vetted.rationale

    def record(outcome: str) -> str:
        return _write_transcript(
            hub,
            kind=kind,
            design_ref=ref,
            message=message,
            handles=clicked,
            rationale=rationale,
            ops=ops,
            outcome=outcome,
            repair=repair,
            context=context,
        )

    if vetted.stage == "reply":
        assert vetted.error is not None
        turn = record(f"{_REJECTED_PREFIX}{vetted.error}")
        return TurnResult(
            applied=False,
            ops=ops,
            rationale=rationale,
            error=vetted.error,
            turn=turn,
            repair=repair,
        )
    if not ops:
        # "cannot be expressed as ops": a valid reply; nothing to apply.
        turn = record(_NOOP_OUTCOME)
        return TurnResult(
            applied=False, ops=[], rationale=rationale, turn=turn, repair=repair
        )
    err = vetted.error
    valid = err is None
    turn = record(
        f"proposal ({len(ops)} op(s), {'valid' if valid else f'INVALID: {err}'})"
    )
    return TurnResult(
        applied=False,
        ops=ops,
        rationale=rationale,
        proposal=ops,
        valid=valid,
        error=err,
        turn=turn,
        repair=repair,
    )


def apply_proposal(
    hub: Hub,
    *,
    kind: DesignKind = "pcb",
    slug: str,
    ops: list[dict[str, Any]] | None = None,
    turn: str | None = None,
    shown: str | None = None,
) -> TurnResult:
    """The human Apply on a proposal:
    :func:`precis_pcb.web.pcb_design.apply_proposal` on the stored proposal
    ``turn`` names, against the snapshot the page showed (``shown``). Ops
    passed in are refused; only what the transcript holds is applied."""
    from precis_pcb.web.pcb_design import apply_proposal as pcb_apply

    if ops is not None:
        return TurnResult(
            applied=False,
            error="PCB Apply accepts only the stored proposal",
            turn=turn,
        )
    return pcb_apply(hub, slug, turn, shown)


__all__ = [
    "SYSTEM_PROMPT",
    "DesignKind",
    "ModelCall",
    "TranscriptTurn",
    "TurnResult",
    "apply_proposal",
    "build_digest",
    "build_prompt",
    "build_repair_prompt",
    "conv_slug",
    "op_vocabulary",
    "parse_reply",
    "pending_proposal",
    "roster",
    "run_turn",
    "transcript",
    "vet_ops",
]
