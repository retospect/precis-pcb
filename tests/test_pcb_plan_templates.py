"""The plan templates ``pcb-pipeline`` and ``route-loop`` and their loop
bodies ``pcb-fix`` and ``route-fix`` (``precis_pcb.plan_templates``).

The tests are the ones precis-mcp had for them in
``tests/test_plans_templates.py`` and ``tests/test_plan_dispatch.py`` at its
commit ``018eb3def``. Nothing registers the templates yet, so each test
calls the minter of this package where the original went through
``precis.plans.templates.TEMPLATES`` or ``mint_body``. The handler test remains an expected failure until the package registers
the templates.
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
from precis.testing.db import id_of
from precis.workers.job_types import plan_dispatch as pd
from precis_pcb import plan_templates as PT
from precis_pcb.plan_templates import BODIES, TEMPLATES


def _meta(records, todo_id: int) -> dict[str, Any]:
    ref = records.get_ref(kind="todo", id=todo_id)
    assert ref is not None
    return dict(ref.meta or {})


def _blocked_by(records, mint):
    by_id = {number: key for key, number in mint.ids.items()}
    return {
        (key, by_id[edge.dst_ref_id])
        for number, key in by_id.items()
        for edge in records.links_for(number, relation="blocked-by", direction="out")
    }


def _body(records, todo_id: int) -> str:
    return "\n".join(
        str(c.text)
        for c in records.chunks.list_chunks_for_ref(todo_id)
        if c.chunk_kind == "todo_body"
    )


def _kinds(records, mint: PlanMint) -> dict[str, str | None]:
    return {k: node_kind(_meta(records, i)) for k, i in mint.ids.items()}


def _parent_of(records, todo_id: int) -> int | None:
    ref = records.get_ref(kind="todo", id=todo_id)
    assert ref is not None
    return ref.parent_id


def _assert_plan_hygiene(records, mint: PlanMint) -> None:
    """Every node validates, carries no llm_tier, is tagged plan:<root>."""
    assert mint.root_id == mint.ids["root"]
    for key, todo_id in mint.ids.items():
        meta = _meta(records, todo_id)
        assert validate_plan_meta(meta) == [], key
        assert "llm_tier" not in meta, key
        tags = {t.value for t in records.tags_for(todo_id)}
        assert f"plan:{mint.root_id}" in tags, key
        assert "STATUS:open" in {
            f"{t.prefix}:{t.value}" for t in records.tags_for(todo_id)
        }, key


def _pcb(seed_board, slug: str = "amp") -> int:
    return seed_board(
        slug,
        dict(
            components=[{"refdes": "R1", "label": "R", "pins": [{"name": "1"}]}],
            nets=[{"name": "SIG"}],
            connections=[{"net": "SIG", "refdes": "R1", "pin": "1"}],
        ),
    )


def _external_blockers(records, todo_id):
    return sorted(
        edge.dst_ref_id
        for edge in records.links_for(todo_id, relation="blocked-by", direction="out")
    )


def _children(records, todo_id):
    return [r.id for r in records.recent_refs(["todo"], parent_id=todo_id, limit=None)]


def _open_tags(records, ref_id: int) -> set[str]:
    return {str(t.value) for t in records.tags_for(ref_id) if t.namespace == "open"}


# -- pcb-pipeline ------------------------------------------------------------


def test_pcb_pipeline_shape(seed_board, records) -> None:
    pcb = _pcb(seed_board)
    mint = TEMPLATES["pcb-pipeline"].mint(records, None, board="pcb:amp")
    assert _kinds(records, mint) == {
        "root": "phase",
        "place": "task",
        "loop": "loop",
        "drc": "task",
        "review": "generator",
    }
    assert "route" not in mint.ids
    assert _blocked_by(records, mint) == {
        ("loop", "place"),
        ("drc", "place"),
        ("review", "drc"),
    }
    # The handle resolves at mint: the job ops carry what their
    # PARAMS_SCHEMA requires, the gate and generator the pb<id> handle.
    # Place and route are one job (td542269): pcb_place with the topo
    # placer and route on.
    assert _meta(records, mint.ids["place"])["op"] == {
        "type": "pcb_place",
        "params": {"pcb_ref_id": pcb, "placer": "topo", "route": True},
    }
    assert _meta(records, mint.ids["drc"])["op"] == {
        "type": "pcb_review",
        "params": {"pcb_ref_id": pcb},
    }
    loop = _meta(records, mint.ids["loop"])["loop"]
    assert loop["until"] == {"kind": "drc-clean", "args": {"board": f"pb{pcb}"}}
    assert loop["body"] == "pcb-fix"
    assert _meta(records, mint.ids["review"])["generate"] == {
        "role": "triage",
        "from": f"pb{pcb}",
    }
    for key in ("drc", "review"):
        assert _parent_of(records, mint.ids[key]) == mint.ids["loop"]
    _assert_plan_hygiene(records, mint)


def test_pcb_pipeline_op_params_pass_the_job_schemas(seed_board, records) -> None:
    # gr542298: plan_dispatch's submit check refused {board} params.
    from precis.workers.job_types import get_job_type

    mint = TEMPLATES["pcb-pipeline"].mint(records, None, board=f"pb{_pcb(seed_board)}")
    for key in ("place", "drc"):
        op = _meta(records, mint.ids[key])["op"]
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
def test_pcb_pipeline_accepts_board_spellings(seed_board, records, spell: Any) -> None:
    pcb = _pcb(seed_board)
    mint = TEMPLATES["pcb-pipeline"].mint(records, None, board=spell(pcb))
    assert _meta(records, mint.ids["place"])["op"]["params"]["pcb_ref_id"] == pcb


@pytest.mark.parametrize("board", ["no-such-board", "", "pb999999999"])
def test_pcb_pipeline_refuses_unknown_board(records, board: str) -> None:
    with pytest.raises(BadInput) as exc:
        TEMPLATES["pcb-pipeline"].mint(records, None, board=board)
    assert "names no pcb design" in exc.value.cause
    assert exc.value.next and 'search {"t": "pcb"' in exc.value.next


@pytest.mark.usefixtures("host_hooks")
def test_pcb_pipeline_until_is_a_live_drc_clean_gate(seed_board, records) -> None:
    from precis.plans.gates import evaluate

    pcb = _pcb(seed_board)
    mint = TEMPLATES["pcb-pipeline"].mint(records, None, board=f"pb{pcb}")
    loop = _meta(records, mint.ids["loop"])["loop"]
    verdict = evaluate(records, loop["until"], todo_id=mint.ids["loop"])
    assert not verdict.open
    assert verdict.why == f"no DRC run yet on pb{pcb}"


# -- pcb-fix -----------------------------------------------------------------


def test_pcb_fix_body_reads_the_board_from_until(seed_board, records) -> None:
    pcb = _pcb(seed_board)
    mint = TEMPLATES["pcb-pipeline"].mint(records, None, board="pcb:amp")
    body = BODIES["pcb-fix"](records, mint.ids["loop"])
    assert set(body.ids) == {"fix", "drc", "review"}
    assert _meta(records, body.ids["drc"])["op"] == {
        "type": "pcb_review",
        "params": {"pcb_ref_id": pcb},
    }
    assert _meta(records, body.ids["review"])["generate"] == {
        "role": "triage",
        "from": f"pb{pcb}",
    }


def test_pcb_fix_body_reads_a_legacy_tests_green_until(seed_board, records) -> None:
    pcb = _pcb(seed_board)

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

    loop = T._run(records, None, build).ids["loop"]
    body = BODIES["pcb-fix"](records, loop)
    assert _meta(records, body.ids["drc"])["op"]["params"] == {"pcb_ref_id": pcb}


def test_pcb_fix_body_refuses_a_loop_naming_no_board(records) -> None:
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

    loop = T._run(records, None, build).ids["loop"]
    with pytest.raises(BadInput, match="names no pcb design"):
        BODIES["pcb-fix"](records, loop)


# -- route-loop --------------------------------------------------------------


def test_route_loop_shape(records) -> None:
    """A loop whose until is an ``answer`` on the loop todo itself, minted
    childless: the tick mints iteration 1 once ``after`` has closed, so a
    loop minted ahead of its prerequisites never fires early (me570353).
    ``context`` is the loop's body, the slicer brief's design section."""
    before = records.insert_ref(
        kind="todo",
        slug=None,
        title="Land the search first.",
        meta={"rotation_root": True},
    ).id
    mint = TEMPLATES["route-loop"].mint(
        records,
        None,
        iterations=3,
        after=f"td{before}",
        context="Spec hub: me1. Pin every code child to lane claude-sub.",
    )
    assert set(mint.ids) == {"root", "loop"}
    assert _kinds(records, mint) == {"root": "phase", "loop": "loop"}
    assert _meta(records, mint.ids["loop"])["loop"] == {
        "max": 3,
        "until": {"kind": "answer"},
        "body": "route-fix",
    }
    assert _body(records, mint.ids["loop"]).startswith("Spec hub: me1.")
    # The only blocked-by edge leaves the plan: the loop waits for `after`.
    assert _external_blockers(records, mint.ids["loop"]) == [before]
    assert _external_blockers(records, mint.ids["root"]) == []
    assert _children(records, mint.ids["loop"]) == []
    _assert_plan_hygiene(records, mint)


def test_route_loop_defaults_and_refusals(records) -> None:
    mint = TEMPLATES["route-loop"].mint(records, None)
    assert _meta(records, mint.ids["loop"])["loop"]["max"] == 6
    assert _body(records, mint.ids["loop"]) == ""
    assert _external_blockers(records, mint.ids["loop"]) == []
    assert TEMPLATES["route-loop"].optional == ("iterations", "after", "context")
    with pytest.raises(BadInput, match="iterations"):
        TEMPLATES["route-loop"].mint(records, None, iterations=0)
    with pytest.raises(BadInput, match="not a todo id"):
        TEMPLATES["route-loop"].mint(records, None, after="soon")
    with pytest.raises(BadInput, match="not found"):
        TEMPLATES["route-loop"].mint(records, None, after="td999999999")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "nothing registers this package's plan templates with precis-mcp "
        "yet: its todo handler answers 'unknown plan template'"
    ),
)
def test_put_mode_plan_route_loop_passes_its_args(records) -> None:
    """The handler passes the route-loop's optional args through
    (``iterations``, ``after``, ``context``). Shipped without them in the
    put signatures (handler and verb), the MCP layer refused the keys
    before the handler ran and the template could not be used."""
    handler = TodoHandler(hub=Hub(store=records))
    before = records.insert_ref(
        kind="todo", slug=None, title="Stage.", meta={"rotation_root": True}
    ).id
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
    assert _meta(records, loop)["loop"]["max"] == 2
    assert _external_blockers(records, loop) == [before]
    assert "Route in math space first." in handler.get(id=loop).body


# -- route-fix ---------------------------------------------------------------


def test_route_fix_body_shape(records) -> None:
    """measure (slicer over the examples gate) -> review (reviewer over the
    slicer's children); the loop todo's body rides into the slicer brief."""
    mint = TEMPLATES["route-loop"].mint(records, None, context="Spec hub: me1.")
    loop = mint.ids["loop"]
    body = BODIES["route-fix"](records, loop, iteration=2)
    assert set(body.ids) == {"measure", "review"}
    assert body.root_id == loop
    measure = _meta(records, body.ids["measure"])
    assert measure["generate"] == {
        "role": "slicer",
        "from": "tests/test_pcb_examples_route.py",
    }
    assert measure["task_class"] == "slicer"
    review = _meta(records, body.ids["review"])
    assert review["generate"] == {
        "role": "reviewer",
        "from": f"td{body.ids['measure']}",
    }
    assert review["task_class"] == "review"
    for todo_id in body.ids.values():
        ref = records.get_ref(kind="todo", id=todo_id)
        assert ref is not None and ref.parent_id == loop
        assert "iteration 2" in str(ref.title)
        assert f"plan:{mint.root_id}" in _open_tags(records, todo_id)
    text = _body(records, body.ids["measure"])
    assert f"td{loop}" in text and "`measure: <origin/main sha>`" in text
    assert PT.ROUTE_ANSWER in text
    command = (
        'PRECIS_TEST_ENV="PRECIS_PCB_LONG_BOARDS=1" '
        'scripts/test tests/test_pcb_examples_route.py -m "slow or not slow"'
    )
    assert text.count(f"`{command}`") == 2
    assert "iteration 2 of 6" in text
    assert text.rstrip().endswith("Spec hub: me1.")
    assert "review: LAND" in _body(records, body.ids["review"])
    assert _blocked_by(records, body) == {("review", "measure")}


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
