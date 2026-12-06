"""Inventory of class hooks and the opt-in database recorder."""

import inspect
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from precis_pcb.hooks import PcbKindHooks
from tests.port_hooks import (
    HOOK_DIFFERS,
    HOOK_LIVE_ONLY,
    HOOK_OPEN,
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


_RECORDING = os.environ.get("PRECIS_PCB_HOOKS_DIR")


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


def _check_hashes(reader, number, meta, call, got, expected, *, database_copper=None):
    """Compute each digest with its own row numbers. Preserve every other field."""
    from precis_pcb.checklist_bridge import _digest, _graph, mech_env_design

    if call.get("anchors") == []:
        graph = _graph(reader, number)
        graph["board"]["meta"].pop("drc_runs_by_phase", None)
        assert graph["board"]["board_id"] == number
        assert got == {"digest": _digest(graph), "missing": []}
        graph["board"]["board_id"] = meta["board_id"]
        assert expected == {"digest": _digest(graph), "missing": []}
        return False

    payload = mech_env_design(reader, number)
    assert got == _digest(payload)
    assert payload["board"]["board_id"] == number
    payload["board"]["board_id"] = meta["board_id"]
    # The first recording predates feature_ids in meta.json. For its sole
    # outline the original digest verifies row 13. New recordings carry the IDs.
    for i, (row, old) in enumerate(
        zip(payload["features"], meta.get("feature_ids", [13]), strict=True), 1
    ):
        assert row["feature_id"] == i
        row["feature_id"] = old
    if _digest(payload) == expected:
        return False
    # _routed inserts exactly these two tracks in descending y order.
    # Prove both complete digests, including all the copper geometry.
    copper = payload["copper"]
    assert [r["segments"][0]["start"][1] for r in copper] == [8, 9]
    copper.reverse()
    if database_copper is not None:
        assert copper == database_copper
    assert _digest(payload) == expected
    return True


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

    from tests.port_hooks import NEVER, _bind, _edit, hook_answer
    from tests.test_pcb_port_ops import _restore
    from tests.test_pcb_port_puts import _host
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
    copper_order = False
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
        if "board_number" in HOOK_DIFFERS.get(case.name, ()) and (
            call.get("anchors") == [] or call.get("name") == "pcb:mech-env"
        ):
            from precis_pcb.design_jobs import JobEdit

            reader = JobEdit.for_number(host, records, meta["ref_id"])
            copper_order |= _check_hashes(
                reader, meta["ref_id"], meta, call, got, expected
            )
        else:
            assert got == expected
        if case.hook == "import_sandbox_run":
            from tests.test_pcb_port_web import _compare_history
            from tests.test_pcb_port_writes import _contents, _documents

            root = folder / "after" / str(i) / slug
            after = _contents(root)
            contents = _documents(docs, slug)
            assert contents == after
            units = [] if case.refused else ["put"]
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

    if copper_order:
        pytest.xfail(HOOK_OPEN[case.name])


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
    from tests.host_memory import MemoryHost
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
    from precis_pcb.design_jobs import JobEdit
    from precis_pcb.handler import PcbHandler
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
    from tests.port_jobs import _board_id
    from tests.port_ops import _part_numbers, _snapshot
    from tests.port_puts import _catalog
    from tests.test_pcb_port_ops import _restore
    from tests.test_pcb_port_puts import _host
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
    hashes = {}
    copper = None
    if "board_number" in kinds:
        hashes["board_id"] = _board_id(store, number)
    if "feature_numbers" in kinds:
        hashes["feature_ids"] = [
            f["feature_id"] for f in store.pcb_features_list(number)
        ]
        copper = store.pcb_copper_list(hashes["board_id"])
    runs = None
    if "run_id" in kinds:
        runs = tuple(store.pcb_drc_findings_latest(n)[0] for n in (number, other))
        assert all(runs)

    copper_order = False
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
        if "board_number" in kinds and (
            right.get("anchors") == [] or right.get("name") == "pcb:mech-env"
        ):
            reader = JobEdit.for_number(host, store, other)
            copper_order |= _check_hashes(
                reader, other, hashes, right, got, expected, database_copper=copper
            )
        else:
            assert got == expected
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
    if copper_order:
        pytest.xfail(HOOK_OPEN[case.name])
