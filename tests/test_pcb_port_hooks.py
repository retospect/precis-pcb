"""Inventory of class hooks and the opt-in database recorder."""

import hashlib
import inspect
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from precis_pcb.hooks import PcbKindHooks
from tests.port_data import recording
from tests.port_hooks import (
    HOOK_DIFFERS,
    HOOK_LIVE_ONLY,
    HOOKS,
    LEFT_OUT,
    NEVER_FOR,
    dump_hooks,
)


def test_hook_inventory():
    assert len({c.name for c in HOOKS}) == len(HOOKS)
    methods = {
        name
        for name, method in vars(PcbKindHooks).items()
        if isinstance(method, staticmethod)
    }
    recorded = {case.hook for case in HOOKS}
    heads = {name.split(".")[0] for name in recorded}
    assert heads.isdisjoint(LEFT_OUT)
    assert all(LEFT_OUT.values())
    assert heads | LEFT_OUT.keys() == methods
    bridge = PcbKindHooks.checklist_bridge()
    assert {
        name
        for name, method in inspect.getmembers(bridge, callable)
        if not name.startswith("_")
    } == {
        name.split(".")[1] for name in recorded if name.startswith("checklist_bridge.")
    }
    assert set(PcbKindHooks.auto_check_evaluators()) == {
        name.split(".")[1]
        for name in recorded
        if name.startswith("auto_check_evaluators.")
    }


_OUT = os.environ.get("PRECIS_PCB_HOOKS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_HOOKS_OUT to an output directory",
)
def test_the_hooks_are_recorded(store):
    dump_hooks(store, Path(os.environ["PRECIS_PCB_HOOKS_OUT"]))


_RECORDING = recording("hooks")


class _Records:
    def __init__(self, meta):
        self.parts = meta.get("part_facts", {})
        self.jobs = {call["run_job"] for call in meta["calls"] if "run_job" in call}
        self.job_reads = []
        self.forbidden = []

    def part_ref_id(self, number):
        part = self.parts.get(number)
        return part["ref_id"] if part else None

    def get_ref(self, *, kind, id):
        if kind == "job":
            self.job_reads.append(id)
            return SimpleNamespace(id=id) if id in self.jobs else None
        if kind == "part":
            return next(
                (
                    SimpleNamespace(meta=p)
                    for p in self.parts.values()
                    if p and p["ref_id"] == id
                ),
                None,
            )
        self.forbidden.append(kind)
        raise AssertionError(kind)

    def __getattr__(self, name):
        self.forbidden.append(name)
        raise AssertionError(name)


def _document_hashes(docs, slug):
    """Build the two payloads from the loaded files without the hook or a host."""
    from precis_pcb import local, route_state
    from precis_pcb.design_files import load_design
    from precis_pcb.design_ops import _kernel_batch
    from precis_pcb.design_reader import DesignReader

    design = load_design(docs, slug)
    batch = _kernel_batch(design, derived=True)
    graph = local.batch_to_graph(batch)
    board = graph["board"]
    board.update(name="main", fold_lines=design.fold_lines or [])
    meta = board["meta"]
    meta.update(design.order or {})
    if design.phase is not None:
        meta["phase"] = design.phase
    for key in ("slug", "last_place", "last_route"):
        meta.pop(key, None)
        for authored in (design.board.get("meta") or {}, design.board_meta or {}):
            if key in authored:
                meta[key] = authored[key]
    for key in ("drc_runs_by_phase", "drc_revisions", "drc_scopes"):
        meta.pop(key, None)
    if isinstance(meta.get("forked_from"), dict):
        meta["forked_from"].pop("ref_id", None)
    if isinstance(meta.get("generated"), dict):
        trace = meta["generated"].get("trace")
        if isinstance(trace, dict):
            trace.pop("run_job", None)
    routes = design.routes or {}
    if routes.get("for") != design.revision():
        routes = {}
    graph["route_status"] = route_state.summarize(
        [(routes.get("routes") or {}).get(n["name"]) or {} for n in graph["nets"]]
    )
    parts = (design.parts or {}).get("parts", {})
    used = set()
    for inst in graph["instances"]:
        number = inst["part_lcsc"]
        if number:
            used.add(number.strip().upper())
        part = parts.get(number, {})
        inst["part_description"] = part.get("description")
        inst["extended_part"] = part.get("basic") is False
        if part.get("params"):
            inst["part_params"] = part["params"]
        inst.pop("room_id", None)
        inst.pop("label_spot", None)
        inst.pop("supply", None)

    def json_order(row):
        return json.dumps(
            row, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    reader = DesignReader(design)
    features = [
        {k: v for k, v in row.items() if k != "feature_id"}
        for row in reader.pcb_features_list(reader.ref_id)
    ]
    copper = [
        {k: v for k, v in row.items() if k != "fixed_id"}
        for row in [*design.fixed_copper, *routes.get("copper", [])]
    ]
    mechanical = {
        "board": board,
        "features": sorted(features, key=json_order),
        "copper": sorted(copper, key=json_order),
        "footprints": {
            k: v
            for k, v in reader.pcb_footprints_for(reader.ref_id).items()
            if k in used
        },
        "local_footprints": reader.pcb_local_footprints_for(reader.ref_id),
    }

    def digest(payload):
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    return digest(graph), digest(mechanical)


def _expected_digest(kinds, call, docs, slug, recorded):
    if "document_fingerprint" in kinds and call.get("anchors") == []:
        whole, _ = _document_hashes(docs, slug)
        return {"digest": whole, "missing": []}
    if "document_mech_env" in kinds and call.get("name") == "pcb:mech-env":
        return _document_hashes(docs, slug)[1]
    return recorded


def _missing_expected(case, call, recorded):
    # The original recording predates the never cases. Keep literal answers
    # for the four probes that read surviving board or check rows on SQL.
    from precis_pcb.checklist_bridge import _digest

    if case.hook == "drc_clean_verdict":
        return [False, f"no DRC run yet on {call['board']}"]
    if case.hook == "checklist_bridge.fingerprint" and not call["anchors"]:
        graph = dict(
            board={"meta": {}},
            instances=[],
            nets=[],
            net_classes={},
            roles={},
            route_status={},
            unconnected=[],
        )
        return {"digest": _digest(graph), "missing": []}
    if call.get("name") == "pcb:mech-env":
        return _digest(
            dict(
                board={"meta": {}},
                features=[],
                copper=[],
                footprints={},
                local_footprints={},
            )
        )
    if call.get("item_name") == "drc-clean":
        return {
            "verdict": None,
            "evidence": {},
            "reason": 'no DRC run recorded — create {"path": "pcb/put", "id": "<id>", "op": "check"}',
        }
    return recorded


def _compare_recording(case, folder):

    from tests.host_fixtures import recording_host as _host
    from tests.port_hooks import NEVER, _bind, _edit, hook_answer
    from tests.test_pcb_port_ops import _restore
    from tests.test_pcb_port_reads import _handler

    meta = json.loads((folder / "meta.json").read_bytes())
    slug = meta["slug"]
    records = _Records(meta) if case.name in HOOK_LIVE_ONLY else None
    if case.name == "067-import-never":
        records.jobs.clear()
    host = _host(meta, records)
    docs = host.documents()
    if ("delete", {}) in case.setup:
        docs.seed_retired(slug, meta["ref_id"])
    if meta.get("after_ref_id") and case.hook == "import_sandbox_run":
        docs.assigned_numbers[slug] = [meta["after_ref_id"]]
    _restore(docs, folder / "before")
    if docs.revision(slug + "/board.json") is not None:
        assert docs.thing(slug) == meta["ref_id"]
    assert len(meta["calls"]) == len(case.calls)
    for i, (template, call) in enumerate(
        zip(case.calls, meta["calls"], strict=True), 1
    ):
        refs = {
            "{todo}": call.get("ref_id"),
            "{job}": call.get("run_job"),
            "{never}": NEVER,
        }
        assert _bind(template, slug, meta["ref_id"], **refs) == call
        if edit := meta.get("edits_before_call", {}).get(str(i)):
            _edit(_handler(host, records), slug, edit)
        expected = json.loads((folder / "answers" / f"{i}.json").read_bytes())
        previous = docs.revision(slug + "/head.json")
        if case.hook == "import_sandbox_run":
            call = {**call, "out_dir": folder / call["out_dir"]}
        got = hook_answer(records, slug, meta["ref_id"], case, call, host=host)
        if "deleted_rows" in HOOK_DIFFERS.get(case.name, ()):
            sibling = folder.parent / NEVER_FOR[case.name]
            if sibling.is_dir():
                expected = json.loads((sibling / "answers" / f"{i}.json").read_bytes())
                if case.hook == "drc_clean_verdict":
                    other = json.loads((sibling / "meta.json").read_bytes())["calls"][
                        i - 1
                    ]
                    expected[1] = expected[1].replace(other["board"], call["board"])
            else:
                expected = _missing_expected(case, call, expected)
        assert got == _expected_digest(
            HOOK_DIFFERS.get(case.name, ()), call, docs, slug, expected
        )
        if case.hook == "import_sandbox_run":
            from tests.test_pcb_port_web import _compare_history
            from tests.test_pcb_port_writes import _contents, _documents

            root = folder / "after" / str(i) / slug
            after = _contents(root)
            contents = _documents(docs, slug)
            assert contents == after
            replayed = case.name == "050-import-new-replay" and i == 2
            units = [] if case.refused or replayed else ["put"]
            if units:
                assert docs.read(slug + "/head.json").json["previous"] == previous
                assert docs.thing(slug) == meta["after_ref_id"]
                if ("delete", {}) in case.setup:
                    assert docs.retired(meta["ref_id"])
                    assert docs.thing(slug) != meta["ref_id"]
            else:
                assert docs.revision(slug + "/head.json") == previous
            _compare_history(docs, slug, root, contents, after, {}, units, None, [])
    if records is not None:
        assert not records.forbidden
        if case.hook == "import_sandbox_run":
            assert records.job_reads == [call["run_job"] for call in meta["calls"]]


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_HOOKS_DIR to the recording",
)
@pytest.mark.parametrize("case", HOOKS, ids=lambda c: c.name)
def test_documents_hook_as_the_recording(case):
    folder = Path(_RECORDING) / case.name
    if not folder.is_dir():
        pytest.skip(f"case missing from the recording: {case.name}")
    _compare_recording(case, folder)


def _bridge_hashes(host, slug):
    bridge = PcbKindHooks.checklist_bridge(host=host)
    number = host.documents().thing(slug)
    return (
        bridge.fingerprint(None, number, []).digest,
        bridge.input_revision(None, number, "pcb:mech-env"),
    )


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_HOOKS_DIR to the recording",
)
def test_recorded_routed_design_matches_both_document_hashes():
    from tests.host_fixtures import MemoryHost
    from tests.test_pcb_port_ops import _restore

    name = "024-input-revisions"
    slug = "hook-" + name
    host = MemoryHost()
    _restore(host.documents(), Path(_RECORDING) / name / "before")
    assert _bridge_hashes(host, slug) == _document_hashes(host.documents(), slug)


def test_verdict_hashes_follow_document_content():
    from precis_pcb.design_files import Design
    from precis_pcb.docstore import Write
    from tests.host_fixtures import MemoryHost

    design = Design(
        "board",
        "Board",
        {
            "components": [{"refdes": "U1", "part": "C123", "pins": [{"name": "1"}]}],
            "connections": [{"refdes": "U1", "pin": "1", "net": "A"}],
            "nets": [{"name": "A"}],
            "features": [{"ftype": "hole", "x": x} for x in (4, 2)],
            "meta": {
                "forked_from": {"ref_id": 81, "slug": "source"},
                "generated": {"trace": {"run_job": 16, "root": "abc"}},
            },
        },
        poses={"U1": {"x": 1, "y": 2}},
        fixed_copper=[{"ctype": "via", "fixed": True, "fixed_id": 83, "net": "A"}],
        footprints={"footprints": {"C123": {"pads": [{"number": "1"}]}}},
        parts={
            "parts": {"C123": {"description": "saved", "basic": False, "params": {}}},
            "missing": [],
        },
        routes={
            "routes": {"A": {"status": "realized"}},
            "planes": [],
            "copper": [
                {"ctype": "track", "net": "A", "width_mm": w} for w in (0.4, 0.2)
            ],
        },
    )

    def hashes(number):
        host = MemoryHost(first_number=number)
        host.catalog.parts["C123"] = {"description": f"live {number}"}
        host.catalog.footprints["C123"] = {"pads": [{"number": str(number)}]}
        # Both exports describe current routes for their authored feature order.
        design.routes["for"] = design.revision()
        files = {
            "board.json": design.board_document(),
            "placement.json": design.placement_document(),
            "routes.json": design.routes_document(),
            "parts.json": {"form": 1, **design.parts},
            "footprints.json": design.footprints,
        }
        docs = host.documents()
        docs.apply([Write("board/" + k, v, expect=None) for k, v in files.items()])
        assert docs.thing("board") == number
        result = _bridge_hashes(host, "board")
        assert result == _document_hashes(docs, "board")
        return result

    whole, mechanical = hashes(7)
    assert hashes(89) == (whole, mechanical)
    design.board["features"].reverse()
    design.routes["copper"].reverse()
    design.fixed_copper[0]["fixed_id"] += 1
    assert hashes(7) == (whole, mechanical)
    design.board["meta"]["forked_from"]["ref_id"] += 1
    design.board["meta"]["generated"]["trace"]["run_job"] += 1
    design.board["components"][0]["room_id"] = 99
    design.board["meta"] |= {
        key: {"netlist": "run"}
        for key in ("drc_revisions", "drc_runs_by_phase", "drc_scopes")
    }
    assert hashes(7) == (whole, mechanical)
    design.poses["U1"]["x"] += 1
    moved, same_mechanical = hashes(7)
    assert moved != whole and same_mechanical == mechanical
    design.board["features"][0]["x"] += 1
    same_graph, changed_feature = hashes(7)
    assert same_graph == moved and changed_feature != mechanical
    design.routes["copper"][0]["width_mm"] += 1
    current_graph, wider_track = hashes(7)
    assert wider_track != changed_feature
    design.parts["parts"]["C123"]["description"] = "revised"
    revised_part, same_geometry = hashes(7)
    assert revised_part != current_graph and same_geometry == wider_track
    design.footprints["footprints"]["C123"]["centroid"] = {"x": 1, "y": 2}
    assert hashes(7)[1] != wider_track


def test_hook_host_signatures():
    for name, method in vars(PcbKindHooks).items():
        if not isinstance(method, staticmethod):
            continue
        params = inspect.signature(method.__func__).parameters
        if (
            "store" in params
            or "host" in params
            or name in {"auto_check_evaluators", "checklist_bridge"}
        ):
            assert params["host"].kind == inspect.Parameter.KEYWORD_ONLY, name
            assert params["host"].default is None, name
    assert list(
        inspect.signature(PcbKindHooks.quest_board_declares_objectives).parameters
    ) == ["quest_meta"]


def test_hook_without_host_reads_database():
    from unittest.mock import Mock

    records = Mock(spec=["pcb_drc_findings_latest"])
    records.pcb_drc_findings_latest.return_value = (None, [])
    assert PcbKindHooks.drc_clean_verdict(records, 7, board="pb7") == (
        False,
        "no DRC run yet on pb7",
    )
    records.pcb_drc_findings_latest.assert_called_once_with(7)


def test_all_hooks_without_design_tables(tmp_path):
    from precis_pcb.checklist_bridge import _digest
    from tests.host_fixtures import MemoryHost
    from tests.port_hooks import _prepare_run

    records = _Records({"calls": [{"run_job": 73}]})
    records.list_refs = lambda **kwargs: []
    records.checklist_get = lambda name: None
    host = MemoryHost()
    slug = "test-board"
    run = tmp_path / "run"
    _prepare_run(run, slug)
    hooks = PcbKindHooks
    assert (
        "created:" in hooks.import_sandbox_run(records, run, run_job=73, host=host).body
    )
    docs = host.documents()
    number = docs.thing(slug)
    assert number and docs.revision(slug + "/trace.json") and records.job_reads == [73]
    assert not hooks.checklist_default_applies(
        records, {"name": "pcb-mech-env"}, number, host=host
    )
    assert hooks.drc_clean_verdict(records, number, board=slug, host=host) == (
        False,
        f"no DRC run yet on {slug}",
    )

    bridge = hooks.checklist_bridge(host=host)
    assert bridge.anchor_exists(records, number, "U1")
    assert bridge.fingerprint(records, number, ["elsewhere"]).digest == _digest(
        {"anchors": {}, "missing": ["elsewhere"]}
    )
    assert bridge.tool_check(records, number, "all-nets-routed").verdict == "fail"
    assert bridge.input_revision(records, number, "pcb:mech-env")
    assert {
        name: check(records, {"pcb": slug}, ref_id=99)
        for name, check in hooks.auto_check_evaluators(host=host).items()
    } == {"placement_legal": False, "route_complete": None, "netlist_drc_clean": None}
    panel = hooks.quest_board_panel(
        records, [SimpleNamespace(kind="pcb", slug=slug, id=number)], host=host
    )
    assert panel["boards"][0]["errors"] == []
    assert not hooks.quest_board_declares_objectives({})
    assert not records.forbidden


def _translate_answer(answer, old, new, *, runs=None):
    """Translate only identities printed by the hook."""
    if isinstance(answer, dict):
        return {k: _translate_answer(v, old, new, runs=runs) for k, v in answer.items()}
    if isinstance(answer, list):
        return [_translate_answer(v, old, new, runs=runs) for v in answer]
    if not isinstance(answer, str):
        return answer
    slug, number = old
    twin, other_number = new
    answer = answer.replace(slug, twin)
    if number is not None:
        answer = re.sub(rf"\bpb{number}\b", f"pb{other_number}", answer)
    if runs:
        left, right = runs
        if answer == left:
            return right
        answer = answer.replace(left[:12], right[:12])
    return answer


@pytest.mark.parametrize("case", HOOKS, ids=lambda c: c.name)
def test_documents_hook_as_the_database(store, tmp_path, case):
    from precis.dispatch import Hub
    from precis_pcb.handler import PcbHandler
    from tests.host_fixtures import recording_host as _host
    from tests.port_hooks import (
        _EDITS,
        _FACT_PART,
        _NO_PART,
        NEVER,
        _bind,
        _edit,
        _outside,
        _prepare_run,
        hook_answer,
        prepare_hook,
    )
    from tests.port_ops import _part_numbers, _snapshot
    from tests.port_puts import _catalog
    from tests.test_pcb_port_ops import _restore
    from tests.test_pcb_port_writes import _contents, _documents

    slug = "hook-" + case.name
    twin = slug + "-twin"
    number = prepare_hook(store, case, slug)
    other = prepare_hook(store, case, twin)
    ids = {}
    before = tmp_path / "before"
    _snapshot(store, before, [twin], ids)
    parts = _part_numbers(store, ids, case.setup)
    if case.name == "024-input-revisions":
        parts += [_FACT_PART, _NO_PART]
    host = _host({"ref_id": other, "catalog": _catalog(store, parts=parts)}, store)
    docs = host.documents()
    if ("delete", {}) in case.setup:
        docs.seed_retired(twin, other)
    _restore(docs, before)
    if docs.revision(twin + "/board.json") is not None:
        assert docs.thing(twin) == other

    refs = {"{never}": NEVER}
    assert not store.fetch_refs_by_ids([NEVER])
    if case.hook.startswith("auto_check_evaluators."):
        refs["{todo}"] = store.insert_ref(kind="todo", slug=None, title=slug).id
    importing = case.hook == "import_sandbox_run"
    import_ids = set(ids)
    if importing:
        if case.refused:
            _snapshot(store, tmp_path / "source-before", [slug], {})
        refs["{job}"] = store.insert_ref(
            kind="job", slug=None, title="sandbox", meta={}
        ).id
        if not case.refused:
            # Reserve the host record for the document put. A retired
            # identity stays retired when the same slug is used again.
            reserved = store.insert_ref(kind="pcb", slug=twin, title=twin).id
            assert reserved != other
            docs.assigned_numbers[twin] = [reserved]
            import_ids.add(reserved)

    hub = Hub(store=store)
    kinds = HOOK_DIFFERS.get(case.name, ())
    runs = None
    if "run_id" in kinds:
        runs = tuple(store.pcb_drc_findings_latest(n)[0] for n in (number, other))
        assert all(runs)

    for i, template in enumerate(case.calls, 1):
        if edit := _EDITS.get(case.name, {}).get(i):
            _edit(PcbHandler(hub=hub), slug, edit)
            _edit(PcbHandler(hub=hub, host=host), twin, edit)
        left = _bind(template, slug, number, **refs)
        right = _bind(template, twin, other, **refs)
        if importing:
            for label, call, design in (("source", left, slug), ("twin", right, twin)):
                folder = tmp_path / label / call["out_dir"]
                folder.parent.mkdir(exist_ok=True)
                _prepare_run(folder, design)
                call["out_dir"] = folder

        expected = hook_answer(store, slug, number, case, left)
        if importing:
            # The SQL import can write the shared job's trace chunk. Only
            # the document import runs between these two record snapshots.
            outside = _outside(store, import_ids, right["run_job"])
        got = hook_answer(store, twin, other, case, right, host=host)
        if importing:
            assert _outside(store, import_ids, right["run_job"]) == outside
        if "deleted_rows" in kinds:
            # Preserve the board handle in the message. Only the query
            # number changes when asking SQL about a number it never had.
            never = dict(left)
            if "spec" in left:
                never["spec"] = dict(left["spec"], pcb=NEVER)
            else:
                never["ref_id"] = NEVER
            expected = hook_answer(store, slug, NEVER, case, never)
        expected = _translate_answer(expected, (slug, number), (twin, other), runs=runs)
        assert got == _expected_digest(kinds, right, docs, twin, expected)
        if importing:
            after = tmp_path / "after" / str(i)
            _snapshot(store, after, [slug], {})
            exported = _contents(after / slug)
            if case.refused:
                # The two setups have their own run IDs and note times.
                # A refusal keeps both designs exactly as they were.
                assert exported == _contents(tmp_path / "source-before" / slug)
                assert _documents(docs, twin) == _contents(before / twin)
            else:
                assert docs.thing(twin) == reserved
                assert exported["board.json"]["title"] == slug
                exported["board.json"]["title"] = twin
                assert _documents(docs, twin) == exported
