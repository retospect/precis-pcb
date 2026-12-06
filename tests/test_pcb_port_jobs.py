"""Case inventory and opt-in database recorder for the three job dispatches."""

import ast
import hashlib
import inspect
import json
import os
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from precis.workers.job_types import get_job_type
from precis_pcb import resolved
from precis_pcb.design_files import design_revision
from precis_pcb.design_reader import RecordsRequired
from precis_pcb.docstore import canonical_json
from precis_pcb.job_types import _job_store, pcb_place
from precis_pcb.session import content_hash
from precis_pcb.session_store import load_snapshot
from precis_pcb.topoplace.runstore import manifest_run_hash
from tests.port_data import recording
from tests.port_jobs import (
    JOB_DIFFERS,
    JOB_LIVE_ONLY,
    JOB_OPEN,
    JOBS,
    LEFT_OUT,
    dump_jobs,
    job_before,
    job_context,
    run_job,
)
from tests.port_reads import DESIGNS
from tests.test_pcb_port_ops import _restore
from tests.test_pcb_port_puts import _host, _revisions
from tests.test_pcb_port_writes import _contents, _documents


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
    accesses = ast.walk(ast.parse(inspect.getsource(pcb_place._place)))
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


def _records(meta):
    """The installed checklists and the host records visible before dispatch."""
    from precis.jobs.checklist_sync import load_checklist_file
    from precis_pcb.checklists import checklists_dir

    # A forbidden design read fails even for a missing design.
    class Records:
        def __init__(self):
            self.unexpected = []

        def __getattr__(self, name):
            self.unexpected.append(name)
            raise AssertionError(f"unexpected records call: {name}")

    records = Records()
    records.recent_refs = lambda *a, **kw: []
    records.part_ref_id = lambda number: None
    files = [load_checklist_file(p) for p in sorted(checklists_dir().glob("*.yaml"))]
    checklists = {
        f.name: dict(id=i, name=f.name, default_for=f.default_for)
        for i, f in enumerate(files, 1)
    }
    verdicts = meta["outside_before"].get("verdicts", {})
    records.checklist_get = checklists.get
    records.checklist_assignment_live = lambda **kw: False
    records.checklist_items_current = lambda i, **kw: [
        dict(row, rev=1) for row in files[i - 1].items
    ]
    records.checklist_verdicts_latest_for_target = lambda checklist_id, **kw: (
        verdicts.get(files[checklist_id - 1].name, {})
    )
    records.checklist_verdict_insert = Mock()
    return records


def _memory_job(host, records, case, meta, *, persist=False):
    job = SimpleNamespace(**meta["outside_before"]["job"])
    ctx, _, result = job_context(records, job, case, host=host, persist=persist)
    spec = get_job_type(case.job_type)
    spec.dispatch(ctx, spec)
    assert host.models.requests == result()["requests"]
    return json.loads(json.dumps(result(), allow_nan=False))


def _compare(
    case, folder, records, meta, expected, after, *, board_id=None, recording=False
):
    host = _host(meta, records)
    slug = meta["slug"]
    docs = host.documents()
    _restore(docs, folder)
    if docs.revision(slug + "/board.json") is not None:
        assert docs.thing(slug) == meta["params"]["pcb_ref_id"]
    head = slug + "/head.json"
    previous = docs.revision(head)
    if board_id is not None:
        reader = _job_store(SimpleNamespace(host=host, store=records), meta["ref_id"])
        graph = _topo_graph(reader, meta["ref_id"])
    # Supply the database run's UUID and clock at their sources. The prompt,
    # summary, findings (including first_seen_at) and documents compare intact.
    with pytest.MonkeyPatch.context() as patch:
        if "new_run" in JOB_DIFFERS.get(case.name, ()):
            check = after[max(k for k in after if k.startswith("checks/"))]
            patch.setattr(
                "precis_pcb.check_run.uuid",
                SimpleNamespace(uuid4=lambda: UUID(check["run"])),
            )
            _clock(patch, "precis_pcb.design_reader", check["at"])
        if "note_time" in JOB_DIFFERS.get(case.name, ()):
            note = json.loads(after["notes.jsonl"].splitlines()[-1])
            _clock(patch, "precis_pcb.design_jobs", note["at"])
        if "snapshot_time" in JOB_DIFFERS.get(case.name, ()):
            _clock(patch, "precis_pcb.design_jobs", after["snapshots/0001.json"]["at"])
        actual = _memory_job(host, records, case, meta, persist=not recording)
    got = _documents(docs, slug)
    assert got == after
    # Export heads describe fresh exports. Check the actual lineage from the
    # loaded head, including separate writes with identical export content.
    ops = []
    current = docs.revision(head)
    while current != previous:
        commit = docs.read(head, current).json
        ops.append(commit["op"])
        current = commit["previous"]
        assert current is not None or previous is None
    if case.job_type == "pcb_place":
        if case.name == "001-place-groups-snap-align":
            # Pose, align marks, and the two preferred-snap stamps.
            units = ["place"] * 4
        elif case.fails and case.name != "024-place-route-off-board":
            units = []
        else:
            units = ["place"]
            if case.params.get("route") and not case.fails:
                units.append("route")
    elif case.job_type == "pcb_review":
        units = ["review"] if "new_run" in JOB_DIFFERS.get(case.name, ()) else []
    else:
        units = ["argue"] if "note_time" in JOB_DIFFERS.get(case.name, ()) else []
    assert list(reversed(ops)) == units
    if board_id is not None and actual != expected:
        # The manifest's two hashes are computed for the number each path
        # read, then every event, file and document compares equal.
        files = _topo_files(actual)
        reference = _topo_files(expected)
        manifest = files["manifest.json"]
        assert manifest["board_hash"] == _graph_hash(graph)
        assert manifest["run_hash"] == manifest_run_hash(manifest)
        graph["board"]["board_id"] = board_id
        manifest["board_hash"] = _graph_hash(graph)
        manifest["run_hash"] = manifest_run_hash(manifest)
        other_platform = False
        if recording and case.name in JOB_OPEN:
            rings = files["masks.json"]["via_prevent"]
            recorded = reference["masks.json"]["via_prevent"]
            if rings != recorded:
                # Everything else is held equal. The case is then reported
                # as an expected failure with the reason of JOB_OPEN.
                files["masks.json"]["via_prevent"] = recorded
                other_platform = True
        assert actual == expected
        if other_platform:
            pytest.xfail(JOB_OPEN[case.name])
    assert actual == expected


def _topo_files(job):
    (files,) = [
        e["kwargs"]["topo_run"]["files"]
        for e in job["events"]
        if "topo_run" in e.get("kwargs", {})
    ]
    return files


def _topo_graph(store, number):
    return resolved.apply(
        store.pcb_graph(number),
        pcb_place._release_topo_slots(store.pcb_netlist_snapshot_latest(number)),
    )


def _graph_hash(graph):
    return hashlib.sha256(
        json.dumps(graph, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def _clock(patch, module, at):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(at).astimezone(tz)

    patch.setattr(module + ".datetime", FixedClock)


_RECORDING = recording("jobs")


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_JOBS_DIR to the recording",
)
@pytest.mark.parametrize("case", JOBS, ids=lambda c: c.name)
def test_documents_job_as_the_recording(case):
    directory = Path(_RECORDING) / case.name
    meta = json.loads((directory / "meta.json").read_bytes())
    records = _records(meta) if case.name in JOB_LIVE_ONLY else None
    if records is not None:
        bare = _host(meta, None)
        _restore(bare.documents(), directory / "before")
        revisions = _revisions(bare.documents())
        with pytest.raises(RecordsRequired, match="checklist_get"):
            _memory_job(bare, None, case, meta)
        assert _revisions(bare.documents()) == revisions
    _compare(
        case,
        directory / "before",
        records,
        meta,
        json.loads((directory / "job.json").read_bytes()),
        _contents(directory / "after" / meta["slug"]),
        board_id=meta["board_id"]
        if "board_number" in JOB_DIFFERS.get(case.name, ())
        else None,
        recording=True,
    )
    if records is not None:
        assert not records.unexpected
        # Everything passed at the insertion boundary, including the anchor
        # fingerprint and job reference. The other columns are host-generated.
        verdicts = meta["outside"]["verdicts"]
        before = meta["outside_before"]["verdicts"]
        inserts = [
            {
                k: v
                for k, v in row.items()
                if k not in {"id", "checked_at", "retired_at"}
            }
            for name, items in verdicts.items()
            for key, row in items.items()
            if row != before[name].get(key)
        ]
        assert [
            c.kwargs for c in records.checklist_verdict_insert.call_args_list
        ] == inserts


def _translate_job(expected, source, twin, snapshots, fixed_ids):
    """Replace identities where the job prints them and in hashes that consume them."""
    old, new = source["ref_id"], twin["ref_id"]
    # Slugs occur in prompts and summary.txt as well as ordinary messages.
    expected = json.loads(json.dumps(expected).replace(source["slug"], twin["slug"]))
    for request in expected["requests"]:
        assert request["ref_id"] == old
        request["ref_id"] = new
    for event in expected["events"]:
        if event["call"] == "record_failure":
            event["message"] = re.sub(
                rf"\bref_id={old}\b", f"ref_id={new}", event["message"]
            )
        kwargs = event.get("kwargs", {})
        if record := kwargs.get("run_record"):
            assert record["params"] == source["params"]
            for field, snapshot in zip(
                ("input_digest", "result_digest"), snapshots, strict=True
            ):
                if record[field] is None:
                    continue
                state = snapshot.session_state()
                assert record[field] == content_hash(
                    snapshot.graph, source["params"], session_state=state
                )
                state["fixed_copper"] = [
                    dict(r, fixed_id=fixed_ids[r["fixed_id"]])
                    for r in state["fixed_copper"]
                ]
                record[field] = content_hash(
                    snapshot.graph, twin["params"], session_state=state
                )
            record["params"] = twin["params"]
            if "ripped_fixed_ids" in record:
                record["ripped_fixed_ids"] = [
                    fixed_ids[i] for i in record["ripped_fixed_ids"]
                ]
        if "topo_run" in kwargs:
            manifest = kwargs["topo_run"]["files"]["manifest.json"]
            assert manifest["job"] == f"jo{source['outside_before']['job']['id']}"
            manifest["job"] = f"jo{twin['outside_before']['job']['id']}"
    return expected


def _translate_design(after, before, twin_before, source, twin, fixed_ids):
    """Carry the twin's setup timestamps and row identities into the expected export."""
    if not after:
        return

    def revision():
        return design_revision(
            after["board.json"], after["placement.json"], after.get("trace.json")
        )

    original_revision = revision()
    board = after["board.json"]
    if board["title"] == source["slug"]:
        board["title"] = twin["slug"]
    for row in after["placement.json"]["fixed_copper"]:
        row["fixed_id"] = fixed_ids[row["fixed_id"]]
    if "routes.json" in after:
        assert after["routes.json"]["for"] == original_revision
        after["routes.json"]["for"] = revision()
    if "notes.jsonl" in after:
        notes = [json.loads(line) for line in after["notes.jsonl"].splitlines()]
        prior = before["notes.jsonl"].splitlines()
        for i, (a, b) in enumerate(
            zip(prior, twin_before["notes.jsonl"].splitlines(), strict=True)
        ):
            assert notes[i] == json.loads(a)
            other = json.loads(b)
            notes[i]["at"] = other["at"]
            assert notes[i] == other
        after["notes.jsonl"] = "".join(canonical_json(n) + "\n" for n in notes).encode()
    prior_times = {}
    for key in sorted(k for k in after if k.startswith("checks/")):
        check = after[key]
        if key in before:
            prior_times[before[key]["at"]] = twin_before[key]["at"]
            assert before[key]["run"] == check["run"]
            check.update(at=twin_before[key]["at"], run=twin_before[key]["run"])
            if check["findings"] == before[key]["findings"]:
                # Left as it was. The twin's own findings can differ where
                # the board draws its title, which is the slug.
                check["findings"] = json.loads(json.dumps(twin_before[key]["findings"]))
        for f in check["findings"]:
            f["first_seen_at"] = prior_times.get(f["first_seen_at"], f["first_seen_at"])
        if check["for"] is not None:
            assert check["for"] == original_revision
            check["for"] = revision()
    for key in (k for k in after if k.startswith("snapshots/")):
        assert after[key]["meta"]["job"] == source["outside_before"]["job"]["id"]
        after[key]["meta"]["job"] = twin["outside_before"]["job"]["id"]


@pytest.mark.parametrize("case", JOBS, ids=lambda c: c.name)
def test_documents_job_as_the_database(store, tmp_path, case):
    from precis.dispatch import Hub
    from precis.jobs.checklist_sync import sync_all
    from precis_pcb.checklists import checklists_dir
    from precis_pcb.handler import PcbHandler
    from tests.port_ops import _snapshot

    assert sync_all(store, src_dir=checklists_dir())["status"] == "ok"
    handler = PcbHandler(hub=Hub(store=store))
    slug = "job-" + case.name
    other = slug + "-twin"
    _, source = job_before(handler, case, slug, tmp_path / "source")
    _, twin = job_before(handler, case, other, tmp_path / "twin")
    number = source["ref_id"]
    before = _contents(tmp_path / "source/before" / slug)
    twin_folder = tmp_path / "twin/before"
    twin_before = _contents(twin_folder / other)

    def fixed_by_geometry(contents):
        return {
            canonical_json({k: v for k, v in row.items() if k != "fixed_id"}): row[
                "fixed_id"
            ]
            for row in contents.get("placement.json", {}).get("fixed_copper", [])
        }

    fixed = fixed_by_geometry(before)
    twin_fixed = fixed_by_geometry(twin_before)
    assert fixed.keys() == twin_fixed.keys()
    fixed_ids = {number: twin_fixed[shape] for shape, number in fixed.items()}
    start = load_snapshot(store, number) if case.job_type == "pcb_place" else None
    board_id = None
    if "board_number" in JOB_DIFFERS.get(case.name, ()):
        original_graph = _topo_graph(store, number)
        twin_graph = _topo_graph(store, twin["ref_id"])
        board_id = twin_graph["board"]["board_id"]

    expected = run_job(store, case, slug)
    _snapshot(store, tmp_path / "after", [slug], {number: slug})
    end = load_snapshot(store, number) if start else None
    expected = _translate_job(expected, source, twin, (start, end), fixed_ids)
    if board_id is not None:
        manifest = _topo_files(expected)["manifest.json"]
        assert manifest["board_hash"] == _graph_hash(original_graph)
        assert manifest["run_hash"] == manifest_run_hash(manifest)
        manifest["board_hash"] = _graph_hash(twin_graph)
        manifest["run_hash"] = manifest_run_hash(manifest)

    after = _contents(tmp_path / "after" / slug)
    _translate_design(after, before, twin_before, source, twin, fixed_ids)
    _compare(case, twin_folder, store, twin, expected, after, board_id=board_id)


def test_job_reads_selection_decisions_as_the_reader_does():
    """A review's fingerprint of a part covers the decisions that selected
    it. They are links in the host's store, and the job reads them as the
    handler's reader does."""
    from precis_pcb.design_jobs import JobEdit
    from precis_pcb.design_reader import ViewReader

    assert JobEdit._decisions is ViewReader._decisions


def test_job_without_host_uses_the_database():
    store = Mock(spec=["get_ref"])
    store.get_ref.return_value = None
    ctx = SimpleNamespace(
        store=store, meta={"params": {"pcb_ref_id": 73}}, record_failure=Mock()
    )
    spec = get_job_type("pcb_review")
    spec.dispatch(ctx, spec)
    store.get_ref.assert_called_once_with(kind="pcb", id=73)
    ctx.record_failure.assert_called_once_with(
        "pcb_review: no pcb design ref_id=73", failure_class="infra"
    )


def _standalone(case):
    from precis_pcb.design_files import design_from_batch, write_design
    from tests.host_memory import MemoryHost

    host = MemoryHost(first_number=73)
    slug = "test-board"
    batch = next(
        c.setup[0][1]["args"] for c in JOBS if c.name == "023-place-force-worse"
    )
    design = design_from_batch(slug, slug, deepcopy(batch))
    for name, body, about in case.questions:
        design.notes.append(
            dict(
                name=name,
                kind="question",
                body=body,
                about=about,
                re=None,
                origin="user",
                at="2000-01-01T00:00:00+00:00",
            )
        )
    write_design(host.documents(), design, expect=None)
    params = dict(case.params, pcb_ref_id=73)
    meta = {
        "slug": slug,
        "ref_id": 73,
        "params": params,
        "outside_before": {"job": dict(title="job", id=88, meta={"params": params})},
    }
    return host, _records(meta), meta


@pytest.mark.parametrize(
    "name,op",
    [
        ("014-review-pass", "review"),
        ("009-argue-geometry", "argue"),
        ("023-place-force-worse", "place"),
    ],
)
def test_host_job_never_reads_design_tables(name, op):
    case = next(c for c in JOBS if c.name == name)
    host, records, meta = _standalone(case)
    result = _memory_job(host, records, case, meta)
    assert [
        event["kind"] for event in result["events"] if event["call"] == "append_chunk"
    ] == ["job_summary"]
    assert all(event["call"] != "record_failure" for event in result["events"])
    assert not records.unexpected
    assert host.documents().read("test-board/head.json").json["op"] == op
    if op == "review":
        records.checklist_verdict_insert.assert_called_once()


def test_placement_loses_a_race_without_changing_the_winners_head(monkeypatch):
    from precis_pcb.design_files import load_design, write_design

    case = next(c for c in JOBS if c.name == "023-place-force-worse")
    host, records, meta = _standalone(case)
    docs = host.documents()
    apply = docs.apply
    winner = {}

    def race(changes):
        monkeypatch.setattr(docs, "apply", apply)
        other = load_design(docs, meta["slug"])
        before = other.revision()
        other.title = "Edited during placement"
        write_design(docs, other, expect=before, op="put")
        winner.update(_revisions(docs))
        return apply(changes)

    monkeypatch.setattr(docs, "apply", race)
    result = _memory_job(host, records, case, meta)
    assert result["events"] == [
        {
            "call": "record_failure",
            "message": "pcb_place: test-board changed while the job ran; nothing written",
            "kwargs": {"failure_class": "non-convergence"},
        }
    ]
    assert winner and _revisions(docs) == winner
