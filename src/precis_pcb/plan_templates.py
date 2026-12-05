"""The plan templates of the pcb kind: ``pcb-pipeline`` and ``route-loop``.

precis-mcp held these in ``precis.plans.templates`` and cut them when the
kind left (its commit ``57e70f37a``): they mint ``pcb_place`` and
``pcb_review`` jobs and name this package's code. They are here on top of
the minter helpers precis-mcp keeps.

**Nothing registers them yet.** precis-mcp has a seam for a plugin's rows
since its commit ``b3f849a0c`` (the entry-point group
``precis.plan_templates``); this package has no entry in it. :data:`TEMPLATES`
and :data:`BODIES` below are the rows to register. Until then
``put(kind='todo', mode='plan', template='pcb-pipeline')`` answers ``unknown
plan template``, and the dispatcher closes a loop whose body is ``pcb-fix``
or ``route-fix`` with "has no minter". Registered, the templates still do
not get their own arguments: at that commit the todo handler passes a fixed
set of names to a template, and ``board``, ``iterations``, ``after`` and
``context`` are not in it.

The slicer brief of ``route-fix`` (:func:`_route_measure_body`) is written
for this repository, where the factory builds router slices: it names the
runner here (``scripts/test``, which needs ``PRECIS_MCP_DIR``), the lint and
the dead-export gate. The rest of the code is as it was at ``018eb3def``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from precis.errors import BadInput, NotFound
from precis.plans.gates import resolve_board
from precis.plans.templates import (
    PlanMint,
    Template,
    _generate,
    _iteration_suffix,
    _loop_context,
    _Minter,
    _phase,
    _reviewer,
    _reviewer_brief,
    _run,
    _run_body,
    _task,
    _todo_ids,
)
from precis.store import Store
from precis.store.types import TODO_BODY_KIND
from precis.utils import handle_registry

#: Iterations a ``pcb-pipeline`` loop runs before it parks.
_PCB_LOOP_MAX = 5

#: ``meta.task_class`` of a pcb fix task. The fix drives the pcb kind, so
#: its session needs the precis MCP: the class keeps the task off the lanes
#: without it, whose fit sets leave the class out.
PCB_TASK_CLASS = "pcb"


# -- pcb-pipeline ------------------------------------------------------------


def _pcb_board(store: Store, raw: Any, *, where: str) -> tuple[int, str]:
    """``(pcb ref id, 'pb<id>' handle)`` for a board spelling; refuses one
    that names no live pcb design."""
    try:
        ref_id = resolve_board(store, raw)
    except (BadInput, NotFound) as e:
        raise BadInput(
            f"{where}: board={raw!r} names no pcb design ({e})",
            next=(
                'search {"t": "pcb", "q": "..."} for the design, then '
                '"template": "pcb-pipeline", "board": "pb<id>"'
            ),
        ) from e
    return ref_id, handle_registry.format_handle("pcb", ref_id)


def _drc_until(board: str) -> dict[str, Any]:
    return {"kind": "drc-clean", "args": {"board": board}}


def mint_pcb_pipeline(
    store: Store, parent_id: int | None = None, *, board: Any
) -> PlanMint:
    """place+route -> a loop whose first iteration is drc -> review, until
    the DRC is clean (max 5). ``board`` is resolved to its pcb ref at mint:
    the job ops carry ``pcb_ref_id``, the gate and titles the ``pb<id>``
    handle."""
    ref_id, handle = _pcb_board(store, board, where="pcb-pipeline")
    params = {"pcb_ref_id": ref_id}

    def build(m: _Minter) -> None:
        m.node("root", f"PCB pipeline for {handle}", _phase())
        m.node(
            "place",
            f"Place {handle}",
            # Place and route are one job: the topo router runs only inside
            # pcb_place (placer='topo', route=True).
            _task(
                {
                    "type": "pcb_place",
                    "params": {**params, "placer": "topo", "route": True},
                }
            ),
            body=f"Run pcb_place (topo placer, route on) on {handle}.",
        )
        loop = m.node(
            "loop",
            f"Check and fix {handle} until the DRC is clean",
            {
                "loop": {
                    "max": _PCB_LOOP_MAX,
                    "until": _drc_until(handle),
                    "body": "pcb-fix",
                }
            },
            blocked_by=("place",),
        )
        # First iteration at mint (the worked example's loop L holds its first
        # body); the tick re-mints a body named 'pcb-fix' while the DRC is dirty.
        m.node(
            "drc",
            f"DRC {handle}",
            _task({"type": "pcb_review", "params": dict(params)}),
            parent=loop,
            body=f"Run the DRC check leg of pcb_review on {handle}.",
            blocked_by=("place",),
        )
        m.node(
            "review",
            f"Review the DRC report of {handle}",
            _generate("triage", handle),
            parent=loop,
            body="Read the DRC report; mint a fix task per violation.",
            blocked_by=("drc",),
        )

    return _run(store, parent_id, build)


# -- route-loop --------------------------------------------------------------


#: Iterations a ``route-loop`` runs before it parks: each one measures the
#: example boards, builds the next fix slices and reviews their lands.
_ROUTE_LOOP_MAX = 6
#: The loop body a ``route-loop`` re-mints (a key of :data:`BODIES`).
ROUTE_FIX_BODY = "route-fix"
#: What every ``route-fix`` iteration measures: the examples route gate.
ROUTE_GATE_TEST = "tests/test_pcb_examples_route.py"
#: The nano rows need the opt-in forwarded into the test container.
#: ``scripts/test`` of this repository runs in the dev container of a
#: precis-mcp checkout: ``PRECIS_MCP_DIR`` names it on the slice host.
ROUTE_GATE_CMD = (
    'PRECIS_TEST_ENV="PRECIS_PCB_LONG_BOARDS=1" '
    f'scripts/test {ROUTE_GATE_TEST} -m "slow or not slow"'
)
#: What a fix slice must leave clean besides the tests: the lint step of
#: this repository's ``scripts/ci`` (``ruff check`` and ``ruff format
#: --check`` with the ruff of the dev group; it needs uv and nothing else).
ROUTE_LINT_CMDS = ("scripts/ci lint",)
#: The gate that fails a public function of the package nothing calls.
ROUTE_DEAD_EXPORT_TEST = "tests/test_pcb_dead_exports.py"
#: The comment a route-fix slicer posts on the loop todo once every board
#: routes fully at DRC 0; the loop's ``answer`` until reads it there.
ROUTE_ANSWER = "answer: all example boards route fully at DRC 0 at <sha>"
_ROUTE_NO_OP = "no-op: all example boards route fully at DRC 0"


def _iterations(raw: Any) -> int:
    if raw in (None, ""):
        return _ROUTE_LOOP_MAX
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        cap = 0
    if cap <= 0:
        raise BadInput(
            f"iterations={raw!r} must be an integer > 0",
            next='"template": "route-loop", "iterations": 6',
        )
    return cap


def mint_route_loop(
    store: Store,
    parent_id: int | None = None,
    *,
    iterations: Any = None,
    after: Any = None,
    context: Any = None,
) -> PlanMint:
    """phase -> loop until an ``answer:`` is the newest comment on the loop
    todo (body ``route-fix``, max ``iterations``, default 6).

    Every iteration (:func:`mint_route_fix`) measures the example boards
    with :data:`ROUTE_GATE_CMD`, mints the next fix slices from the failing
    nets and reviews their lands; its slicer posts :data:`ROUTE_ANSWER` on
    the loop todo once every board routes fully at DRC 0, and the loop's
    ``answer`` until closes it (``gates.evaluate`` reads a loop's until on
    the loop todo itself).

    No first iteration is minted here: the tick mints iteration 1 once the
    loop is unblocked and childless, so a loop minted ahead of its
    prerequisites does not fire early (me570353: a premature job eats a
    retry). ``after`` names the todos the loop waits for (``blocked-by``
    links, ``'td1, td2'``). ``context`` becomes the loop todo's body and
    rides verbatim into every iteration's slicer brief: the design
    pointers, lane pins and rulings a fresh session has no memory of."""
    cap = _iterations(iterations)
    waits = _todo_ids(store, after, arg="after", template="route-loop")
    ctx = str(context or "").strip()

    def build(m: _Minter) -> None:
        m.node("root", "Route every example board fully at DRC 0", _phase())
        loop = m.node(
            "loop",
            "Example boards · measured, sliced, built and reviewed until every "
            "board routes fully at DRC 0 · loop",
            {
                "loop": {
                    "max": cap,
                    "until": {"kind": "answer"},
                    "body": ROUTE_FIX_BODY,
                }
            },
            body=ctx or None,
        )
        for tid in waits:
            m.store.add_link(
                src_ref_id=loop, dst_ref_id=tid, relation="blocked-by", conn=m.conn
            )

    return _run(store, parent_id, build)


# -- loop bodies -------------------------------------------------------------


def mint_pcb_fix(
    store: Store, loop_todo_id: int, *, iteration: int | None = None, **_ctx: Any
) -> PlanMint:
    """fix -> drc -> review generator, for the board the loop's ``until``
    gate names (``drc-clean {board: 'pb<id>'}``; a loop minted before that
    kind existed carries ``tests-green {range: 'drc:<board>'}``, also read)."""
    loop, root = _loop_context(store, loop_todo_id)
    until = loop.get("until") if isinstance(loop.get("until"), dict) else {}
    args = (until or {}).get("args") or {}
    if (until or {}).get("kind") == "drc-clean":
        raw = str(args.get("board") or "").strip()
    else:
        rng = str(args.get("range") or "")
        raw = rng[4:].strip() if rng.startswith("drc:") else ""
    if not raw:
        raise BadInput(
            f"pcb-fix on td{loop_todo_id}: meta.loop.until names no board "
            f"(want {{'kind': 'drc-clean', 'args': {{'board': 'pb<id>'}}}}, "
            f"got {until!r})",
            next="mint the loop with the pcb-pipeline template",
        )
    ref_id, board = _pcb_board(store, raw, where=f"pcb-fix on td{loop_todo_id}")
    suffix = _iteration_suffix(iteration)

    def build(m: _Minter) -> None:
        m.node(
            "fix",
            f"Fix the DRC violations of {board}{suffix}",
            _task(task_class=PCB_TASK_CLASS),
            body=(
                f"Fix the violations the last DRC review of {board} listed; "
                "re-route where a fix needs it."
            ),
        )
        m.node(
            "drc",
            f"DRC {board}{suffix}",
            _task({"type": "pcb_review", "params": {"pcb_ref_id": ref_id}}),
            body=f"Run the DRC check leg of pcb_review on {board}.",
            blocked_by=("fix",),
        )
        m.node(
            "review",
            f"Review the DRC report of {board}{suffix}",
            _generate("triage", board),
            body="Read the DRC report; mint a fix task per violation.",
            blocked_by=("drc",),
        )

    return _run_body(store, loop_todo_id, root, build)


def _todo_body(store: Store, todo_id: int) -> str:
    """The todo's details body (its ``todo_body`` chunks), or ``''``."""
    return "\n".join(
        str(c.text)
        for c in store.chunks.list_chunks_for_ref(todo_id)
        if c.chunk_kind == TODO_BODY_KIND and c.text
    ).strip()


def _route_measure_body(
    loop_id: int, iteration: int | None, cap: Any, context: str
) -> str:
    """The route-fix slicer's brief: measure, then answer or slice.

    Written for this repository, where the factory builds router slices:
    its runner (``scripts/test`` with ``PRECIS_MCP_DIR``), its lint and its
    dead-export gate."""
    which = f"iteration {iteration} of {cap}" if iteration else "an iteration"
    lint = " and ".join(f"`{c}`" for c in ROUTE_LINT_CMDS)
    text = (
        "Measure the example boards of precis-pcb on origin/main and mint the "
        f"next router fix slices: {which} of the loop td{loop_id}, which closes "
        f"when an `answer:` comment is the newest on td{loop_id}.\n\n"
        f"Step 0. Read the newest comment on td{loop_id}. If it starts `answer:` "
        "(every board already routes fully at DRC 0), run nothing and make "
        f"`{_ROUTE_NO_OP}` the first line of your final message.\n\n"
        f"Step 1, measure. Run `{ROUTE_GATE_CMD}` in the checkout of precis-pcb "
        "(the nano rows take 25–90 minutes each). `scripts/test` here runs in "
        "the dev container of a precis-mcp checkout that `PRECIS_MCP_DIR` "
        "names; when it is unset the runner exits 2 and says so: then measure "
        "nothing, mint nothing and say that in your final message. Record per "
        "board: routable, routed, failed, drc_errors, seconds and the cause "
        "(the assertion text carries failed= and unrouted= net names; a "
        "LocalError names the corridor). A strict XPASS means that board is "
        "complete and its xfail row is stale. Post the table as one "
        f"`measure: <origin/main sha>` comment on td{loop_id}, one line per "
        "board.\n\n"
        "Step 2. If every board ran and is complete and no xfail row is left: post "
        f"`{ROUTE_ANSWER}` on td{loop_id} (it must be the newest comment there) "
        f"and make `{_ROUTE_NO_OP}` the first line of your final message.\n\n"
        "Step 3. Otherwise mint child todos under this todo (args parent_id = "
        "this todo's id), each a code slice a builder in a fresh worktree of "
        "precis-pcb executes from the body alone. Group the failing nets by "
        "cause (pins walled off at the pad; copper withdrawn by the short or "
        "connectivity guard; CorridorOverflow before routing; via sites "
        "refused; unresolved crossings) and read each cause's code path before "
        "writing: src/precis_pcb/topoplace/wires.py (build_wires, _Corridor, "
        "_ViaPlanter, _Shove), realise.py (_route_pass, _guarded_branches, "
        "plan_route, assign_layers), shove.py, mesh.py, crossings.py, "
        "copper_index.py. Each child body names: the goal; the boards and nets "
        "it targets with today's numbers; the mechanism to change with every "
        "entry point as module::function; the file set; acceptance in one "
        f"place: a unit test for the mechanism; `{ROUTE_GATE_CMD}` with no "
        "board worse and the targeted rows improved by a stated number or "
        "flipped from xfail to a plain pass in the same commit (docstring table "
        f"updated); {lint} clean; `scripts/test {ROUTE_DEAD_EXPORT_TEST}` "
        "passing (a new public function of the package needs a caller outside "
        "tests/); tests/test_pcb_topoplace_invariant.py left alone (its ledger "
        'rows skip on the slice host); encoding="utf-8" on text IO; one commit '
        "`type(scope): what (td<child>)` via `git commit -F`. A stale xfail row "
        "is flipped by the fix child that completes the board; a board that "
        "XPASSes with nothing left to fix gets one child that flips its row "
        "and updates the table. Sequence children whose file sets overlap with "
        "blocked-by links (edges, never prose). Mint at most four children. "
        "Set a child's meta.op only as the design context below says (the "
        "closing section's model pin is for children that need the precis MCP, "
        "and none here does).\n\n"
        "Commit nothing yourself."
    )
    if context:
        text += f"\n\nDesign context (the body of td{loop_id}, verbatim):\n\n{context}"
    return text


def mint_route_fix(
    store: Store, loop_todo_id: int, *, iteration: int | None = None, **_ctx: Any
) -> PlanMint:
    """measure (slicer generator: runs the examples gate, posts the
    ``measure:`` table on the loop todo, mints the next fix slices or the
    ``answer:`` that closes the loop) -> review (reviewer generator over the
    slicer's children). The loop todo's body is the design context every
    iteration's slicer gets verbatim (:func:`mint_route_loop`)."""
    loop, root = _loop_context(store, loop_todo_id)
    suffix = _iteration_suffix(iteration)
    context = _todo_body(store, loop_todo_id)

    def build(m: _Minter) -> None:
        measure = m.node(
            "measure",
            "Example boards · measured on origin/main, stale rows flipped, next "
            f"fix slices minted{suffix} · slicer",
            _generate("slicer", ROUTE_GATE_TEST),
            body=_route_measure_body(loop_todo_id, iteration, loop.get("max"), context),
        )
        m.node(
            "review",
            "Fix slices · landed diffs read against their briefs, one verdict "
            f"posted{suffix} · reviewer",
            _reviewer(measure),
            body=(
                _reviewer_brief(measure, slices=True)
                + f"\n\nNo child todo under td{measure} (the boards were complete, "
                "or nothing has landed)? Post `review: LAND`."
            ),
            blocked_by=("measure",),
        )

    return _run_body(store, loop_todo_id, root, build)


#: The rows ``precis.plans.templates.TEMPLATES`` had for the two templates.
TEMPLATES: dict[str, Template] = {
    t.name: t
    for t in (
        Template(
            "pcb-pipeline",
            ("board",),
            "place+route -> drc/review loop until the DRC is clean",
            mint_pcb_pipeline,
        ),
        Template(
            "route-loop",
            (),
            "measure the example boards -> slicer mints the next fix slices -> "
            "review their lands; loop until the slicer answers that every board "
            "routes fully at DRC 0 (max 'iterations'; waits for 'after'; "
            "'context' rides into every slicer brief)",
            mint_route_loop,
            optional=("iterations", "after", "context"),
        ),
    )
}

#: Loop body name -> minter, the rows ``precis.plans.templates.BODIES`` had.
BODIES: dict[str, Callable[..., PlanMint]] = {
    "pcb-fix": mint_pcb_fix,
    ROUTE_FIX_BODY: mint_route_fix,
}

__all__ = [
    "BODIES",
    "ROUTE_ANSWER",
    "ROUTE_DEAD_EXPORT_TEST",
    "ROUTE_FIX_BODY",
    "ROUTE_GATE_CMD",
    "ROUTE_GATE_TEST",
    "ROUTE_LINT_CMDS",
    "TEMPLATES",
    "mint_pcb_fix",
    "mint_pcb_pipeline",
    "mint_route_fix",
    "mint_route_loop",
]
