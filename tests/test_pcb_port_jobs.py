"""Case inventory and opt-in database recorder for the three job dispatches."""

import ast
import inspect
import os
import re
from pathlib import Path

import pytest

from precis_pcb.job_types import pcb_place
from tests.port_jobs import JOBS, LEFT_OUT, dump_jobs
from tests.port_reads import DESIGNS


def test_job_case_names_and_inputs():
    assert len({c.name for c in JOBS}) == len(JOBS)
    assert {c.job_type for c in JOBS} == {"pcb_place", "pcb_argue", "pcb_review"}
    for c in JOBS:
        assert re.fullmatch(r"[0-9]{3}-[a-z0-9]+(?:-[a-z0-9]+)*", c.name)
        assert c.design is None or c.design in DESIGNS
        assert all(
            verb in {"put", "delete"} and isinstance(kw, dict) for verb, kw in c.setup
        )
        if c.previous:
            assert c.previous in JOBS and c.previous.previous is None


def test_placement_cases_cover_dispatch_options_and_outcomes():
    places = [c for c in JOBS if c.job_type == "pcb_place"]
    ok = [c for c in places if not c.fails]
    assert all(c.model is None for c in places)
    for c in places:
        (queued,) = [
            kw["args"]
            for verb, kw in c.setup
            if kw.get("args", {}).get("op") == "place"
        ]
        assert {k: v for k, v in queued.items() if k != "op"} == c.params
        assert 0 < c.params["iters"] <= 500 and isinstance(c.params["seed"], int)

    # A new dispatch option must acquire a case (or a reason). Also cover
    # the combinations: route is real work only with the topo placer.
    accesses = ast.walk(ast.parse(inspect.getsource(pcb_place._dispatch)))
    options = {
        n.args[0].value
        for n in accesses
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "params"
        and n.func.attr == "get"
        and isinstance(n.args[0], ast.Constant)
    }
    covered = set().union(*(c.params for c in ok))
    assert options <= covered | LEFT_OUT.keys()
    assert pcb_place.PARAMS_SCHEMA["properties"].keys() <= covered | LEFT_OUT.keys() | {
        "pcb_ref_id"
    }
    assert all(reason.strip() for reason in LEFT_OUT.values())
    assert {"route op", "replay", "dry_run"} <= LEFT_OUT.keys()
    assert any("placer" not in c.params for c in ok)
    assert any(
        c.params.get("placer") == "topo" and not c.params.get("route") for c in ok
    )
    assert any(c.params.get("preset") == "flow" for c in ok)
    assert any(
        c.params.get("placer") == "topo"
        and c.params.get("route")
        and c.previous in ok
        and not c.previous.params.get("route")
        for c in ok
    )
    assert all(
        any(c.params.get(key) is True for c in ok)
        for key in ("groups", "snap", "force")
    )
    assert any(c.fails and ("delete", {}) in c.setup for c in places)
    # Board-dependent work cannot be counted by option names alone.
    by_outcome = {c.name.split("-", 2)[2]: c for c in places}
    for outcome in (
        "groups-snap-align",
        "rip-fixed",
        "slots",
        "route-two-nets",
        "route-singleton",
    ):
        assert not by_outcome[outcome].fails
    for outcome in ("empty", "pin-conflict", "refuse-worse", "route-off-board"):
        assert by_outcome[outcome].fails
    refused, forced = by_outcome["refuse-worse"], by_outcome["force-worse"]
    assert forced.setup[:-1] == refused.setup[:-1] and not forced.fails
    assert forced.params == {**refused.params, "force": True}


def test_argument_and_review_cases_cover_answers_and_no_work():
    argue = [c for c in JOBS if c.job_type == "pcb_argue"]
    review = [c for c in JOBS if c.job_type == "pcb_review"]
    for cases in (argue, review):
        assert any(c.fails and c.model is not None for c in cases)
        assert any(c.fails and c.model is None for c in cases)
        assert any(not c.fails and c.model is None for c in cases)
    answered = [c for c in argue if c.model and not c.fails]
    assert len({c.model for c in answered}) >= 3
    assert {c.name.split("-", 2)[2] for c in answered} >= {
        "geometry",
        "change",
        "verification",
    }
    assert all(c.questions for c in answered)
    assert any(c.questions and c.model == "" and c.fails for c in argue)
    assert any(not c.questions and not c.fails for c in argue)
    assert {
        c.model["verdict"] for c in review if isinstance(c.model, dict) and not c.fails
    } >= {"pass", "fail", "not_checkable"}
    assert any(
        c.previous in review
        and not c.previous.fails
        and not c.fails
        and [kw["args"]["op"] for _, kw in c.setup] == ["move", "review"]
        for c in review
    )


_OUT = os.environ.get("PRECIS_PCB_JOBS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_JOBS_OUT to an output directory",
)
def test_the_jobs_are_recorded(store):
    dump_jobs(store, Path(os.environ["PRECIS_PCB_JOBS_OUT"]))
