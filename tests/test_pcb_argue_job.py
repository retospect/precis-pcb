"""``pcb_argue`` job — the LLM acts on a design's open argument notes
(docs/backlog/pcb-argue-with-design.md slice 2).

The worker uses the memory host for its model requests, design, and job.
"""

from __future__ import annotations

from typing import Any

import pytest

from precis.dispatch import Hub
from precis.handlers.job import JobHandler
from precis.utils.llm.router import LlmResult, Tier
from precis.utils.notes import open_questions
from precis.workers.job_types import get_job_type, known_job_types
from precis.workers.registry import SERVICES_BY_NAME, ServiceKind
from precis_pcb import argue
from precis_pcb.handler import PcbHandler
from precis_pcb.job_types import pcb_argue as pa


def _design(*, outline: bool = False) -> dict[str, Any]:
    args: dict[str, Any] = {
        "components": [
            {
                "refdes": r,
                "label": "resistor",
                "footprint": "local-R",
                "pins": [{"name": "1", "pad": "1"}, {"name": "2", "pad": "2"}],
            }
            for r in ("R1", "R2")
        ],
        "nets": [{"name": "SIG"}],
        "connections": [{"net": "SIG", "refdes": "R1", "pin": "1"}],
        "footprints": [
            {
                "name": "local-R",
                "pads": [
                    {
                        "number": "1",
                        "x": -0.5,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    },
                    {
                        "number": "2",
                        "x": 0.5,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    },
                ],
            }
        ],
    }
    if outline:
        args["features"] = [
            {
                "ftype": "outline",
                "geom": {"path": [[0, 0], [40, 0], [40, 20], [0, 20]]},
            }
        ]
    return args


@pytest.fixture
def pcb(store):
    return PcbHandler(hub=Hub(store=store))


def _seed(pcb, store, slug="argue-board", *, outline: bool = False):
    pcb.put(id=slug, args=_design(outline=outline))
    store.pcb_move_instance(_ref(store, slug).id, "R1", x=10.0, y=10.0, rot=0)
    store.pcb_move_instance(_ref(store, slug).id, "R2", x=20.0, y=10.0, rot=0)
    return _ref(store, slug)


def _specs(notes):
    from precis.utils.notes import NoteSpec

    return [
        NoteSpec(
            name=n["name"],
            kind=n["kind"],
            body=n["body"],
            re=n["re"],
            about=list(n["about"]),
            origin=n["origin"],
            created_at=n["created_at"],
        )
        for n in notes
    ]


def _document_seed(seed_board, records, slug="argue-board", *, outline=False):
    batch = _design(outline=outline)
    for part in batch["components"]:
        part.update(x={"R1": 10.0, "R2": 20.0}[part["refdes"]], y=10.0, rot=0)
    seed_board(slug, batch)
    return _ref(records, slug)


def _ref(store, slug):
    ref = store.get_ref(kind="pcb", id=slug)
    assert ref is not None
    return ref


def _result(text: str | None, error: str | None = None) -> LlmResult:
    return LlmResult(
        text=text or "",
        cost_usd=0.0,
        turns_used=1,
        model="fake",
        tier=Tier.MEDIUM,
        error=error,
    )


def _fake_route(answer: str = "R1 sits 10.0mm from R2; no clearance finding."):
    def route(req):
        return _result(answer)

    return route


def _failing_route(req):
    return _result(None, error="backend down")


# ── registration ──────────────────────────────────────────────────────


def test_registered_as_inproc_bounded_job_type():
    spec = get_job_type("pcb_argue")
    assert spec is not None
    assert spec.compatible_executors == frozenset({"job_inproc"})
    assert "pcb_argue" in known_job_types()
    svc = SERVICES_BY_NAME["pcb_argue"]
    assert svc.kind is ServiceKind.JOB
    assert svc.uses_model


@pytest.mark.db_only(reason="core JobHandler validates the parent kind by SQL")
def test_pcb_parent_kind_accepts_the_job(pcb, store):
    ref = _seed(pcb, store)
    resp = JobHandler(hub=pcb.hub).put(
        job_type="pcb_argue",
        executor="job_inproc",
        parent_id=ref.id,
        params={"pcb_ref_id": ref.id},
    )
    assert "job" in resp.body


# ── _finding_touches ──────────────────────────────────────────────────


def _f(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        rule="clearance",
        severity="error",
        where="w",
        detail="d",
        objects=[],
        margin_mm=None,
        source="placement-drc",
    )
    base.update(kw)
    return base


def test_finding_touches_net_part_pin():
    f = _f(
        objects=(
            {"ctype": "track", "net": "HV_RAIL"},
            {"ctype": "pad", "refdes": "U1", "pin": "3", "net": "SIG"},
        )
    )
    assert pa._finding_touches(f, "net:HV_RAIL")
    assert pa._finding_touches(f, "U1")
    assert pa._finding_touches(f, "U1.3")
    assert not pa._finding_touches(f, "U1.4")
    assert not pa._finding_touches(f, "net:GND")
    assert not pa._finding_touches(f, "U2")


def test_finding_touches_feature_and_object_handles():
    edge = _f(rule="board_edge_clearance", where="board edge", detail="0.1mm short")
    assert pa._finding_touches(edge, "feature:outline")
    assert pa._finding_touches(edge, "outline:0")
    via = _f(objects=({"ctype": "via", "net": "GND", "x": 12.3, "y": 4.5},))
    assert pa._finding_touches(via, "via:12.3:4.5")
    assert not pa._finding_touches(via, "via:12.3:9.9")
    silk = _f(rule="silk_edge_clearance", objects=({"ctype": "silk", "refdes": "U7"},))
    assert pa._finding_touches(silk, "silk:F.SilkS:refdes:U7")


# ── _evidence ─────────────────────────────────────────────────────────


def test_evidence_quotes_findings_distances_and_measures():
    findings = [
        _f(
            rule="clearance",
            detail="copper clearance 0.02mm < JLC min 0.09mm",
            objects=({"ctype": "pad", "refdes": "R1", "pin": "2", "net": "SIG"},),
            margin_mm=-0.07,
        ),
        _f(rule="unrelated", objects=({"ctype": "track", "net": "OTHER"},)),
    ]
    graph = {
        "instances": [
            {"refdes": "R1", "x": 0.0, "y": 0.0},
            {"refdes": "R2", "x": 10.0, "y": 0.0},
        ],
        "nets": [],
    }
    verdicts = [
        {
            "metric": "separation",
            "over": "R1, R2",
            "verdict": "VIOLATED",
            "value": 10.0,
            "goal": 30.0,
            "reason": "keep apart",
        },
    ]
    ev = pa._evidence(
        ["R1", "R2"],
        [argue.Resolved("R1", "part", {}), argue.Resolved("R2", "part", {})],
        findings,
        graph,
        verdicts,
        ["machinery ran pads-only"],
    )
    text = "\n".join(ev)
    assert "pads-only" in text
    assert "clearance 0.02mm" in text
    assert "unrelated" not in text
    assert "R1<->R2: 10.000mm" in text
    assert "VIOLATED" in text


def test_evidence_whole_design_argument_gets_error_findings():
    findings = [
        _f(severity="error", rule="clearance", detail="0.02mm"),
        _f(severity="warn", rule="octilinear", detail="non-45deg"),
    ]
    ev = pa._evidence([], [], findings, {"instances": [], "nets": []}, [], [])
    text = "\n".join(ev)
    assert "clearance" in text
    assert "octilinear" not in text


# ── dispatch ──────────────────────────────────────────────────────────


def test_dispatch_model_failure_leaves_the_question_open(
    seed_board, records, host, run_job, job_reader, design
):
    ref = _document_seed(seed_board, records)
    job_reader(ref.id).pcb_note_insert(
        ref.id, name="q-why", kind="question", body="why is R1 here?", about=["R1"]
    )
    host.models.answers.append(_failing_route(None))
    result = run_job("pcb_argue", ref.id)
    # Every call failed -> the job itself fails, the question stays open
    # ("recorded, unanswered", never a fabricated answer).
    assert any(e["call"] == "record_failure" for e in result["events"])
    notes = design(ref.slug).notes
    assert [n["kind"] for n in notes] == ["question"]
    assert [
        q.name
        for q in open_questions(_specs(job_reader(ref.id).pcb_notes_list(ref.id)))
    ] == ["q-why"]


def test_dispatch_handles_typed_in_body_are_resolved(
    seed_board, records, host, run_job, job_reader, design
):
    ref = _document_seed(seed_board, records)
    job_reader(ref.id).pcb_note_insert(
        ref.id,
        name="q-net",
        kind="question",
        body="is net:SIG too close to R2?",
        about=[],
    )
    host.models.answers.append(_fake_route()(None))
    run_job("pcb_argue", ref.id)
    notes = design(ref.slug).notes
    (answer,) = [n for n in notes if n["kind"] == "answer"]
    # Typed-but-unclicked handles resolve too (the grammar's own rule).
    assert "net:SIG" in answer["about"]
    assert "R2" in answer["about"]


# ── feature:outline on the Edge_Cuts group ────────────────────────────


def test_fab_svg_stamps_feature_outline_only_when_a_features_row(
    seed_board, handler, records
):
    ref = _document_seed(seed_board, records, outline=True)
    body = handler.get(id=ref.slug, view="svg", args={"level": "fab"}).body
    assert 'id="layer-Edge_Cuts"' in body
    assert (
        'id="layer-Edge_Cuts" class="layer" fill="#f0d000" data-handle="feature:outline"'
        in body
    )

    bare = _document_seed(seed_board, records, slug="argue-board-bare", outline=False)
    body = handler.get(id=bare.slug, view="svg", args={"level": "fab"}).body
    assert 'data-handle="feature:outline"' not in body
