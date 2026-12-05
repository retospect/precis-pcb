"""The plan templates ``pcb-pipeline`` and ``route-loop`` and their loop
bodies ``pcb-fix`` and ``route-fix`` (``precis_pcb.plan_templates``).

The tests are the ones precis-mcp had for them in
``tests/test_plans_templates.py`` and ``tests/test_plan_dispatch.py`` at its
commit ``018eb3def``. Nothing registers the templates yet, so each test
calls the minter of this package where the original went through
``precis.plans.templates.TEMPLATES`` or ``mint_body``. Two tests need the
registration itself: the dispatcher test makes it for its own length, the
handler test is an expected failure until the package registers the rows.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from precis.dispatch import Hub
from precis.errors import BadInput
from precis.handlers.todo import TodoHandler
from precis.plans import templates as T
from precis.plans.nodes import node_kind, validate_plan_meta
from precis.plans.templates import PlanMint
from precis.store import Store, Tag
from precis.testing.db import id_of
from precis.workers.job_types import plan_dispatch as pd
from precis.workers.job_types import release_poll as rp
from precis_pcb import plan_templates as PT
from precis_pcb.plan_templates import BODIES, TEMPLATES


@pytest.fixture
def handler(hub: Hub) -> TodoHandler:
    return TodoHandler(hub=hub)


def _meta(store: Store, todo_id: int) -> dict[str, Any]:
    ref = store.get_ref(kind="todo", id=todo_id)
    assert ref is not None
    return dict(ref.meta or {})


def _blocked_by(store: Store, mint: PlanMint) -> set[tuple[str, str]]:
    """``(blocked key, blocker key)`` pairs among the minted nodes."""
    by_id = {v: k for k, v in mint.ids.items()}
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT src_ref_id, dst_ref_id FROM links "
            "WHERE relation = 'blocked-by' AND src_ref_id = ANY(%s)",
            (list(mint.ids.values()),),
        ).fetchall()
    return {(by_id[s], by_id[d]) for s, d in rows}


def _body(store: Store, todo_id: int) -> str:
    return "\n".join(
        str(c.text)
        for c in store.chunks.list_chunks_for_ref(todo_id)
        if c.chunk_kind == "todo_body"
    )


def _kinds(store: Store, mint: PlanMint) -> dict[str, str | None]:
    return {k: node_kind(_meta(store, i)) for k, i in mint.ids.items()}


def _parent_of(store: Store, todo_id: int) -> int | None:
    ref = store.get_ref(kind="todo", id=todo_id)
    assert ref is not None
    return ref.parent_id


def _assert_plan_hygiene(store: Store, mint: PlanMint) -> None:
    """Every node validates, carries no llm_tier, is tagged plan:<root>."""
    assert mint.root_id == mint.ids["root"]
    for key, todo_id in mint.ids.items():
        meta = _meta(store, todo_id)
        assert validate_plan_meta(meta) == [], key
        assert "llm_tier" not in meta, key
        tags = {t.value for t in store.tags_for(todo_id)}
        assert f"plan:{mint.root_id}" in tags, key
        assert "STATUS:open" in {
            f"{t.prefix}:{t.value}" for t in store.tags_for(todo_id)
        }, key


def _pcb(store: Store, slug: str = "amp") -> int:
    ref, _created, _counts = store.pcb_apply(
        slug=slug,
        title=slug,
        components=[{"refdes": "R1", "label": "R", "pins": [{"name": "1"}]}],
        nets=[{"name": "SIG"}],
        connections=[{"net": "SIG", "refdes": "R1", "pin": "1"}],
    )
    return int(ref.id)


def _external_blockers(store: Store, todo_id: int) -> list[int]:
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT dst_ref_id FROM links WHERE relation = 'blocked-by' "
            "AND src_ref_id = %s ORDER BY dst_ref_id",
            (todo_id,),
        ).fetchall()
    return [int(r[0]) for r in rows]


def _children(store: Store, todo_id: int) -> list[int]:
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT ref_id FROM refs WHERE kind = 'todo' AND parent_id = %s "
            "ORDER BY ref_id",
            (todo_id,),
        ).fetchall()
    return [int(r[0]) for r in rows]


def _status(store: Store, ref_id: int) -> str | None:
    for t in store.tags_for(ref_id):
        if t.prefix == "STATUS":
            return str(t.value)
    return None


def _open_tags(store: Store, ref_id: int) -> set[str]:
    return {str(t.value) for t in store.tags_for(ref_id) if t.namespace == "open"}


def _finish_live_jobs(store: Store) -> int:
    """The fake run_slice: every live job succeeds and closes its task."""
    with store.pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT r.ref_id, r.parent_id FROM refs r
             WHERE r.kind = 'job' AND NOT EXISTS (
                   SELECT 1 FROM ref_tags rt JOIN tags t USING (tag_id)
                    WHERE rt.ref_id = r.ref_id AND t.namespace = 'STATUS'
                      AND t.value IN ('succeeded', 'failed', 'cancelled'))
            """
        ).fetchall()
    for job_id, parent_id in rows:
        store.add_tag(
            int(job_id),
            Tag.closed("STATUS", "succeeded"),
            set_by="system",
            replace_prefix=True,
        )
        store.add_tag(
            int(parent_id),
            Tag.closed("STATUS", "done"),
            set_by="system",
            replace_prefix=True,
        )
    return len(rows)


# -- pcb-pipeline ------------------------------------------------------------


def test_pcb_pipeline_shape(store: Store) -> None:
    pcb = _pcb(store)
    mint = TEMPLATES["pcb-pipeline"].mint(store, None, board="pcb:amp")
    assert _kinds(store, mint) == {
        "root": "phase",
        "place": "task",
        "loop": "loop",
        "drc": "task",
        "review": "generator",
    }
    assert "route" not in mint.ids
    assert _blocked_by(store, mint) == {
        ("loop", "place"),
        ("drc", "place"),
        ("review", "drc"),
    }
    # The handle resolves at mint: the job ops carry what their
    # PARAMS_SCHEMA requires, the gate and generator the pb<id> handle.
    # Place and route are one job (td542269): pcb_place with the topo
    # placer and route on.
    assert _meta(store, mint.ids["place"])["op"] == {
        "type": "pcb_place",
        "params": {"pcb_ref_id": pcb, "placer": "topo", "route": True},
    }
    assert _meta(store, mint.ids["drc"])["op"] == {
        "type": "pcb_review",
        "params": {"pcb_ref_id": pcb},
    }
    loop = _meta(store, mint.ids["loop"])["loop"]
    assert loop["until"] == {"kind": "drc-clean", "args": {"board": f"pb{pcb}"}}
    assert loop["body"] == "pcb-fix"
    assert _meta(store, mint.ids["review"])["generate"] == {
        "role": "triage",
        "from": f"pb{pcb}",
    }
    for key in ("drc", "review"):
        assert _parent_of(store, mint.ids[key]) == mint.ids["loop"]
    _assert_plan_hygiene(store, mint)


def test_pcb_pipeline_op_params_pass_the_job_schemas(store: Store) -> None:
    # gr542298: plan_dispatch's submit check refused {board} params.
    from precis.workers.job_types import get_job_type

    mint = TEMPLATES["pcb-pipeline"].mint(store, None, board=f"pb{_pcb(store)}")
    for key in ("place", "drc"):
        op = _meta(store, mint.ids[key])["op"]
        spec = get_job_type(op["type"])
        assert spec is not None
        assert pd._params_problem(spec.params_schema, op["params"]) is None
        assert isinstance(op["params"]["pcb_ref_id"], int)


@pytest.mark.parametrize(
    "spell",
    [
        lambda _i: "amp",
        lambda _i: "pcb:amp",
        lambda i: f"PB{i}",
        lambda i: str(i),
        lambda i: i,
    ],
    ids=["slug", "pcb:slug", "handle", "id-str", "id-int"],
)
def test_pcb_pipeline_accepts_board_spellings(store: Store, spell: Any) -> None:
    pcb = _pcb(store)
    mint = TEMPLATES["pcb-pipeline"].mint(store, None, board=spell(pcb))
    assert _meta(store, mint.ids["place"])["op"]["params"]["pcb_ref_id"] == pcb


@pytest.mark.parametrize("board", ["no-such-board", "", "pb999999999"])
def test_pcb_pipeline_refuses_unknown_board(store: Store, board: str) -> None:
    with pytest.raises(BadInput) as exc:
        TEMPLATES["pcb-pipeline"].mint(store, None, board=board)
    assert "names no pcb design" in exc.value.cause
    assert exc.value.next and 'search {"t": "pcb"' in exc.value.next


def test_pcb_pipeline_until_is_a_live_drc_clean_gate(store: Store) -> None:
    from precis.plans.gates import evaluate

    pcb = _pcb(store)
    mint = TEMPLATES["pcb-pipeline"].mint(store, None, board=f"pb{pcb}")
    loop = _meta(store, mint.ids["loop"])["loop"]
    verdict = evaluate(store, loop["until"], todo_id=mint.ids["loop"])
    assert not verdict.open
    assert verdict.why == f"no DRC run yet on pb{pcb}"


# -- pcb-fix -----------------------------------------------------------------


def test_pcb_fix_body_reads_the_board_from_until(store: Store) -> None:
    pcb = _pcb(store)
    mint = TEMPLATES["pcb-pipeline"].mint(store, None, board="pcb:amp")
    body = BODIES["pcb-fix"](store, mint.ids["loop"])
    assert set(body.ids) == {"fix", "drc", "review"}
    assert _meta(store, body.ids["drc"])["op"] == {
        "type": "pcb_review",
        "params": {"pcb_ref_id": pcb},
    }
    assert _meta(store, body.ids["review"])["generate"] == {
        "role": "triage",
        "from": f"pb{pcb}",
    }


def test_pcb_fix_body_reads_a_legacy_tests_green_until(store: Store) -> None:
    pcb = _pcb(store)

    def build(m: T._Minter) -> None:
        m.node("root", "Plan", {"auto_close": True})
        m.node(
            "loop",
            "Loop",
            {
                "loop": {
                    "max": 5,
                    "until": {"kind": "tests-green", "args": {"range": "drc:pcb:amp"}},
                    "body": "pcb-fix",
                }
            },
        )

    loop = T._run(store, None, build).ids["loop"]
    body = BODIES["pcb-fix"](store, loop)
    assert _meta(store, body.ids["drc"])["op"]["params"] == {"pcb_ref_id": pcb}


def test_pcb_fix_body_refuses_a_loop_naming_no_board(store: Store) -> None:
    def build(m: T._Minter) -> None:
        m.node("root", "Plan", {"auto_close": True})
        m.node(
            "loop",
            "Loop",
            {
                "loop": {
                    "max": 5,
                    "until": {"kind": "drc-clean", "args": {"board": "pb999999999"}},
                    "body": "pcb-fix",
                }
            },
        )

    loop = T._run(store, None, build).ids["loop"]
    with pytest.raises(BadInput, match="names no pcb design"):
        BODIES["pcb-fix"](store, loop)


# -- route-loop --------------------------------------------------------------


def test_route_loop_shape(handler: TodoHandler, store: Store) -> None:
    """A loop whose until is an ``answer`` on the loop todo itself, minted
    childless: the tick mints iteration 1 once ``after`` has closed, so a
    loop minted ahead of its prerequisites never fires early (me570353).
    ``context`` is the loop's body, the slicer brief's design section."""
    before = id_of(
        handler.put(text="Land the search first.", meta={"rotation_root": True}).body
    )
    mint = TEMPLATES["route-loop"].mint(
        store,
        None,
        iterations=3,
        after=f"td{before}",
        context="Spec hub: me1. Pin every code child to lane claude-sub.",
    )
    assert set(mint.ids) == {"root", "loop"}
    assert _kinds(store, mint) == {"root": "phase", "loop": "loop"}
    assert _meta(store, mint.ids["loop"])["loop"] == {
        "max": 3,
        "until": {"kind": "answer"},
        "body": "route-fix",
    }
    assert _body(store, mint.ids["loop"]).startswith("Spec hub: me1.")
    # The only blocked-by edge leaves the plan: the loop waits for `after`.
    assert _external_blockers(store, mint.ids["loop"]) == [before]
    assert _external_blockers(store, mint.ids["root"]) == []
    assert _children(store, mint.ids["loop"]) == []
    _assert_plan_hygiene(store, mint)


def test_route_loop_defaults_and_refusals(store: Store) -> None:
    mint = TEMPLATES["route-loop"].mint(store, None)
    assert _meta(store, mint.ids["loop"])["loop"]["max"] == 6
    assert _body(store, mint.ids["loop"]) == ""
    assert _external_blockers(store, mint.ids["loop"]) == []
    assert TEMPLATES["route-loop"].optional == ("iterations", "after", "context")
    with pytest.raises(BadInput, match="iterations"):
        TEMPLATES["route-loop"].mint(store, None, iterations=0)
    with pytest.raises(BadInput, match="not a todo id"):
        TEMPLATES["route-loop"].mint(store, None, after="soon")
    with pytest.raises(BadInput, match="not found"):
        TEMPLATES["route-loop"].mint(store, None, after="td999999999")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "nothing registers this package's plan templates with precis-mcp "
        "yet: its todo handler answers 'unknown plan template'"
    ),
)
def test_put_mode_plan_route_loop_passes_its_args(
    handler: TodoHandler, store: Store
) -> None:
    """The handler passes the route-loop's optional args through
    (``iterations``, ``after``, ``context``). Shipped without them in the
    put signatures (handler and verb), the MCP layer refused the keys
    before the handler ran and the template could not be used."""
    before = id_of(handler.put(text="Stage.", meta={"rotation_root": True}).body)
    resp = handler.put(
        mode="plan",
        template="route-loop",
        iterations=2,
        after=f"td{before}",
        context="Route in math space first.",
    )
    assert "route-loop" in resp.body
    tree = handler.get(id=id_of(resp.body), view="tree").body
    match = re.search(r"td(\d+) \S+ Example boards", tree)
    assert match is not None, tree
    loop = int(match.group(1))
    assert _meta(store, loop)["loop"]["max"] == 2
    assert _external_blockers(store, loop) == [before]
    assert "Route in math space first." in handler.get(id=loop).body


# -- route-fix ---------------------------------------------------------------


def test_route_fix_body_shape(store: Store) -> None:
    """measure (slicer over the examples gate) -> review (reviewer over the
    slicer's children); the loop todo's body rides into the slicer brief."""
    mint = TEMPLATES["route-loop"].mint(store, None, context="Spec hub: me1.")
    loop = mint.ids["loop"]
    body = BODIES["route-fix"](store, loop, iteration=2)
    assert set(body.ids) == {"measure", "review"}
    assert body.root_id == loop
    measure = _meta(store, body.ids["measure"])
    assert measure["generate"] == {
        "role": "slicer",
        "from": "tests/test_pcb_examples_route.py",
    }
    assert measure["task_class"] == "slicer"
    review = _meta(store, body.ids["review"])
    assert review["generate"] == {
        "role": "reviewer",
        "from": f"td{body.ids['measure']}",
    }
    assert review["task_class"] == "review"
    for todo_id in body.ids.values():
        ref = store.get_ref(kind="todo", id=todo_id)
        assert ref is not None and ref.parent_id == loop
        assert "iteration 2" in str(ref.title)
        assert f"plan:{mint.root_id}" in _open_tags(store, todo_id)
    text = _body(store, body.ids["measure"])
    assert f"td{loop}" in text and "`measure: <origin/main sha>`" in text
    assert PT.ROUTE_ANSWER in text
    command = (
        'PRECIS_TEST_ENV="PRECIS_PCB_LONG_BOARDS=1" '
        'scripts/test tests/test_pcb_examples_route.py -m "slow or not slow"'
    )
    assert text.count(f"`{command}`") == 2
    assert "iteration 2 of 6" in text
    assert text.rstrip().endswith("Spec hub: me1.")
    assert "review: LAND" in _body(store, body.ids["review"])
    assert _blocked_by(store, body) == {("review", "measure")}


def test_route_fix_brief_is_written_for_this_repository() -> None:
    """The factory builds router slices here. Every ``src/...py`` and
    ``tests/...py`` path the brief names is a file of this repository, and
    the checks it asks for are the ones this repository has: its runner
    (which needs a precis-mcp checkout), its lint, its dead-export gate."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = PT._route_measure_body(1, 1, 6, "")
    named = set(re.findall(r"\b(?:src|tests)/[\w/]+\.py\b", text))
    assert {
        "src/precis_pcb/topoplace/wires.py",
        PT.ROUTE_GATE_TEST,
        PT.ROUTE_DEAD_EXPORT_TEST,
    } <= named
    assert sorted(p for p in named if not (root / p).is_file()) == []
    for name in ("realise.py", "shove.py", "mesh.py", "crossings.py"):
        assert name in text and (root / "src/precis_pcb/topoplace" / name).is_file()

    runner = (root / "scripts" / "test").read_text(encoding="utf-8")
    assert "PRECIS_MCP_DIR" in text and "PRECIS_MCP_DIR" in runner
    assert "PRECIS_TEST_ENV" in PT.ROUTE_GATE_CMD and "PRECIS_TEST_ENV" in runner
    # precis-mcp's runner had a type-check lane; the one here has none.
    assert "--typecheck" not in text and "--typecheck" not in runner
    steps = (root / "scripts" / "ci").read_text(encoding="utf-8")
    for command in PT.ROUTE_LINT_CMDS:
        assert f"`{command}`" in text
        script, step = command.split()
        assert script == "scripts/ci" and f"\n        {step}) step_" in steps


def test_childless_route_loop_mints_its_first_iteration_once_unblocked(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """me570353: minted childless behind ``after``, the loop fires nothing;
    the pass after the prerequisite closes mints iteration 1, and the next
    pass mints nothing more while that iteration is open.

    The tick mints a body it finds in precis-mcp's table of loop bodies.
    The test puts ``route-fix`` into ``precis.plans.templates.BODIES`` for
    its own length; registered, the body is there from start-up."""
    monkeypatch.delenv("PRECIS_FACTORY", raising=False)
    # The engine-review gate reads the cut range from git: stub its seam.
    monkeypatch.setattr(rp, "_git_lands", lambda: ([], "0" * 40))
    monkeypatch.setitem(T.BODIES, PT.ROUTE_FIX_BODY, BODIES[PT.ROUTE_FIX_BODY])

    def build(m: T._Minter) -> None:
        m.node("root", "Prerequisite", {"auto_close": True})
        m.node("stage", "Land the search", {"op": "run_slice"}, body="Build it.")

    pre = T._run(store, None, build)
    mint = TEMPLATES["route-loop"].mint(store, None, after=f"td{pre.ids['stage']}")
    loop = mint.ids["loop"]

    res = pd.run_pass(store)
    assert res.loops_minted == 0
    assert _children(store, loop) == []

    _finish_live_jobs(store)  # the prerequisite's task lands
    res = pd.run_pass(store)
    assert res.loops_minted == 1
    assert len(_children(store, loop)) == 2
    assert _meta(store, loop)["loop"]["count"] == 1
    assert _status(store, loop) == "open"

    assert pd.run_pass(store).loops_minted == 0
    assert len(_children(store, loop)) == 2
