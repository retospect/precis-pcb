"""Coverage of the remaining writes and their opt-in database recorder."""

import json
import os
import re
from collections import defaultdict
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from precis.errors import BadInput
from precis.jobs.checklist_sync import load_checklist_file
from precis.utils import handle_registry
from precis_pcb.checklists import checklists_dir
from precis_pcb.design_files import design_revision, list_designs
from precis_pcb.design_ops import OP_NAMES
from precis_pcb.design_reader import RecordsRequired
from precis_pcb.docstore import Delete, Write
from tests.host_memory import MemoryHost
from tests.port_ops import (
    LEFT_OUT,
    OP_DIFFERS,
    OP_LIVE_ONLY,
    OP_OPEN,
    OPS,
    dump_ops,
    op_answer,
)
from tests.port_reads import DESIGNS
from tests.test_pcb_port_puts import _host, _revisions
from tests.test_pcb_port_reads import _handler
from tests.test_pcb_port_writes import _contents, _documents


def test_remaining_writes_have_successes_and_a_refusal():
    inventory = json.loads(Path(__file__).with_name("port_inventory.json").read_bytes())
    required = set(inventory["ops"]) - set(OP_NAMES)
    required.update(
        {"delete", "link", "bare", "title", "tags", "untags", "note", "log"}
    )
    successes = defaultdict(set)
    refusals = set()
    for case in OPS:
        assert case.design is None or case.design in DESIGNS
        assert case.op in required
        covered = set()
        for i, (verb, kw) in enumerate(case.calls, 1):
            assert verb in {"put", "link", "delete"}
            if verb == "put":
                op = kw.get("args", {}).get("op")
                kinds = (
                    {op}
                    if op
                    else ({"title", "tags", "untags"} & kw.keys() or {"bare"})
                )
            else:
                kinds = {verb}
            covered.update(kinds)
            if case.refused and i == len(case.calls):
                refusals.update(kinds)
                assert case.op in kinds
            else:
                for kind in kinds:
                    successes[kind].add(case.name)
        assert case.op in covered, case.name
    for op in required:
        if op in LEFT_OUT:
            assert LEFT_OUT[op].strip()
        else:
            assert len(successes[op]) >= (1 if op == "batch_upload_link" else 2), op
            assert op in refusals, op


def test_case_names_are_unique():
    names = [case.name for case in OPS]
    assert len(set(names)) == len(names)


_OUT = os.environ.get("PRECIS_PCB_OPS_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_OPS_OUT to an output directory",
)
def test_the_ops_are_recorded(store):
    dump_ops(store, Path(os.environ["PRECIS_PCB_OPS_OUT"]))


def _restore(docs, folder):
    changes = []
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder)
        if path.is_file() and "archive" not in name.parts:
            data = path.read_bytes()
            changes.append(
                Write(
                    name.as_posix(),
                    json.loads(data) if path.suffix == ".json" else data,
                    expect=docs.revision(name.as_posix()),
                )
            )
    present = {c.name for c in changes}
    changes.extend(
        Delete(n, expect=docs.revision(n)) for n in docs.names() if n not in present
    )
    docs.apply(changes)


def _compare(directory, case, records=None):
    meta = json.loads((directory / "meta.json").read_bytes())
    slug = meta["slug"]
    calls = deepcopy(case.calls)
    for (_, kw), (_, recorded) in zip(calls, meta["calls"], strict=True):
        if kw.get("target") == "quest:{id}":
            assert re.fullmatch(r"quest:[1-9]\d*", recorded["target"])
            kw["target"] = recorded["target"]
        if case.name == "035-import-epro-update":
            kw["args"]["source"] = f"export:pb{meta['ref_id']}"
    assert [list(call) for call in calls] == meta["calls"]
    host = _host(meta, records)
    queue = Mock(wraps=host.jobs.queue)
    host.jobs.queue = queue
    docs = host.documents()
    identities = defaultdict(list)
    for n, s in sorted(meta["ref_ids"].items(), key=lambda pair: int(pair[0])):
        identities[s].append(int(n))
    docs.assigned_numbers = {s: ids.copy() for s, ids in identities.items()}
    allocated = {s: 0 for s in identities}
    _restore(docs, directory / "before")
    handler = _handler(host, records)
    slugs = {slug, *meta["ref_ids"].values()}
    before_slugs = set(list_designs(docs))
    open_calls = []
    fork_at = None
    for i, call in enumerate(calls, 1):
        queue.reset_mock()
        key = case.name, i
        before = _revisions(docs)
        jobs = len(host.jobs.queued)
        expected = (directory / "answers" / f"{i}.txt").read_bytes().decode()
        folder = directory / "after" / str(i)
        if records is None and key in OP_LIVE_ONLY:
            with pytest.raises(
                RecordsRequired, match=r"\w+ requires the host's records store"
            ):
                op_answer(handler, slug, call)
            assert _revisions(docs) == before
            queue.assert_not_called()
            assert len(host.jobs.queued) == jobs
            _restore(docs, folder)
            before_slugs = set(list_designs(docs))
            continue
        actual = op_answer(handler, slug, call)
        if expected.startswith("REFUSED "):
            assert _revisions(docs) == before
        got = {s: _documents(docs, s) for s in slugs}
        after = {s: _contents(folder / s) for s in slugs}
        fields = OP_DIFFERS.get(key, set())
        if "new_run" in fields:
            (name,) = set(got[slug]) - {n.removeprefix(slug + "/") for n in before}
            assert name.startswith("checks/")
            check, recorded = got[slug][name], after[slug][name]
            run, at = check["run"], check["at"]
            assert re.fullmatch(r"[a-f0-9]{32}", run)
            assert datetime.fromisoformat(at).tzinfo is not None
            actual = actual.replace(
                "# check — run " + run[:8], "# check — run " + recorded["run"][:8], 1
            )
            check.update(run=recorded["run"], at=recorded["at"])
            for f in check["findings"]:
                if f["first_seen_at"] == at:
                    f["first_seen_at"] = recorded["at"]
        if "baseline_revisions" in fields:
            pattern = r"(?<= at revision )[0-9a-f]{8}\b"
            assert (
                len(re.findall(pattern, actual))
                == len(re.findall(pattern, expected))
                == 2
            )
            actual, expected = (
                re.sub(pattern, "<revision>", body) for body in (actual, expected)
            )
        if "fork_time" in fields:
            copy = slug + "-copy"
            contents = got[copy]
            board = contents["board.json"]
            stamp = board["batch"]["meta"]["forked_from"]
            if fork_at is None:
                fork_at = stamp["at"]
                assert datetime.fromisoformat(fork_at).tzinfo is not None
            assert stamp["at"] == fork_at
            assert contents["routes.json"]["for"] == design_revision(
                board, contents["placement.json"], contents.get("trace.json")
            )
            stamp["at"] = after[copy]["board.json"]["batch"]["meta"]["forked_from"][
                "at"
            ]
            contents["routes.json"]["for"] = design_revision(
                board, contents["placement.json"], contents.get("trace.json")
            )
        if "order_time" in fields:
            order = got[slug]["order.json"]["jlc_order"]
            assert datetime.fromisoformat(order["added_at"]).tzinfo is not None
            order["added_at"] = after[slug]["order.json"]["jlc_order"]["added_at"]
        if "job_id" in fields:
            (job,) = meta["jobs"][i - 1]
            number = host.jobs._answers[job["idem_key"]].ref_id
            actual = actual.replace(
                f"created job id={number} (", f"created job id={job['ref_id']} (", 1
            )
            actual = actual.replace(
                f'"path": "job/get", "id": {number}}}',
                f'"path": "job/get", "id": {job["ref_id"]}}}',
                1,
            )
        if key in OP_OPEN and (actual != expected or got != after):
            # Only these two witnesses exchange places, in the answer and
            # in the detail of the new connectivity finding.
            pair = "(-5.000,8.000) on B.Cu; (-5.000,9.000) on B.Cu"
            swapped = "; ".join(reversed(pair.split("; ")))
            (finding,) = [f for f in check["findings"] if f["rule"] == "connectivity"]
            assert actual.count(pair) == finding["detail"].count(pair) == 1
            actual = actual.replace(pair, swapped)
            finding["detail"] = finding["detail"].replace(pair, swapped)
            open_calls.append(OP_OPEN[key])
        assert actual == expected
        assert got == after
        assert (
            [c.kwargs for c in queue.call_args_list]
            == host.jobs.queued[jobs:]
            == [
                {
                    **{
                        k: row[k]
                        for k in ("parent_id", "params", "job_type", "idem_key")
                    },
                    "executor": "claude_inproc"
                    if row["job_type"] == "datasheet_facts"
                    else "job_inproc",
                }
                for row in meta["jobs"][i - 1]
            ]
        )
        live = set(list_designs(docs))
        assert live == {s for s in slugs if after[s]}
        for name in live:
            number = identities[name][allocated[name]]
            if "same_thing" in fields:
                # The database gave the design put under a deleted slug a
                # new record. The host keeps the thing of the slug.
                assert allocated[name] and number != identities[name][0]
                number = identities[name][0]
            assert docs.thing(name) == number
        for name in before_slugs - live:
            allocated[name] += 1
        before_slugs = live
        if "catalog_after" in meta:
            assert {
                n: host.catalog.footprint(n)
                for n in meta["catalog_after"][i - 1]["footprints"]
            } == meta["catalog_after"][i - 1]["footprints"]

    return open_calls


_RECORDING = os.environ.get("PRECIS_PCB_OPS_DIR")


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_OPS_DIR to the recording",
)
@pytest.mark.parametrize("case", OPS, ids=lambda c: c.name)
def test_documents_op_as_the_recording(case):
    opened = _compare(Path(_RECORDING) / case.name, case)
    if opened:
        pytest.xfail("\n".join(opened))


def test_documents_op_as_the_database(store, tmp_path):
    dump_ops(store, tmp_path)
    opened = []
    for case in OPS:
        opened.extend(_compare(tmp_path / case.name, case, records=store))
    if opened:
        pytest.xfail("\n".join(opened))


def _records(case, meta):
    """The same host-side inputs that _prepare supplied the recorder."""
    methods = [
        "tx",
        "recent_refs",
        "links_for",
        "fetch_refs_by_ids",
        "add_link",
        "add_tag",
        "remove_tag",
        "live_slug_owner",
        "get_ref",
        "part_ref_id",
        "tags_for",
        "checklist_get",
        "checklist_items_current",
        "checklist_assignment_live",
        "checklist_verdicts_latest_for_target",
        "resolve_handle",
        "valid_relations",
        "relation_constraints",
        "ancestors",
        "add_link_or_propose",
        "remove_link",
    ]
    records = Mock(spec=methods)
    records.tx.side_effect = lambda: nullcontext(object())
    records.recent_refs.return_value = records.links_for.return_value = []
    records.fetch_refs_by_ids.return_value = {}
    records.live_slug_owner.return_value = None
    records.tags_for.return_value = []
    numbers = {
        row["part_lcsc"]: i
        for i, row in enumerate(meta["catalog"]["availability"], 1000)
        if row["basic"] is not None
    }
    records.part_ref_id.side_effect = numbers.get

    def get_ref(*, kind, id, **kw):
        if kind == "part" and id in numbers.values():
            force = case.name == "041-datasheets-force"
            return SimpleNamespace(
                id=id,
                kind=kind,
                meta={
                    "datasheet_pull": {
                        "status": "failed",
                        "reason": "no_url",
                        "at": "2000-01-01T00:00:00Z",
                    }
                }
                if force
                else {},
            )
        if (
            case.op == "link"
            and kind == "quest"
            and id == int(meta["calls"][0][1]["target"].split(":")[1])
        ):
            return SimpleNamespace(id=id, kind=kind, meta={})
        return None

    records.get_ref.side_effect = get_ref
    if case.op == "review":
        files = [
            load_checklist_file(p) for p in sorted(checklists_dir().glob("*.yaml"))
        ]
        records.checklist_get.side_effect = lambda name: next(
            (
                dict(id=i, name=f.name, default_for=f.default_for)
                for i, f in enumerate(files)
                if f.name == name
            ),
            None,
        )
        records.checklist_items_current.side_effect = lambda index, **kw: [
            dict(row, rev=1) for row in files[index].items
        ]
        records.checklist_assignment_live.return_value = False
        records.checklist_verdicts_latest_for_target.return_value = {}
    if case.op == "link":
        records.resolve_handle.side_effect = lambda handle: SimpleNamespace(
            kind="quest",
            ref_id=handle_registry.parse(handle)[2],
            chunk_ord=None,
            redirected_from=None,
        )
        records.valid_relations.return_value = set()
        records.relation_constraints.return_value = {
            "serves": SimpleNamespace(
                slug="serves",
                constrained=True,
                domain_kinds=None,
                range_kinds=None,
                functional=False,
                acyclic=True,
            )
        }
        records.ancestors.return_value = []
        edges = set()

        def add(*, conn, **edge):
            edges.add(tuple(sorted(edge.items())))

        def remove(*, conn, **edge):
            key = tuple(sorted(edge.items()))
            if key not in edges:
                return 0
            edges.remove(key)
            return 1

        records.add_link_or_propose.side_effect = add
        records.remove_link.side_effect = remove
    return records


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_OPS_DIR to the recording",
)
@pytest.mark.parametrize(
    "case",
    [c for c in OPS if any(n == c.name for n, _ in OP_LIVE_ONLY)],
    ids=lambda c: c.name,
)
def test_recorded_ops_with_host_records(case):
    directory = Path(_RECORDING) / case.name
    meta = json.loads((directory / "meta.json").read_bytes())
    opened = _compare(directory, case, records=_records(case, meta))
    if opened:
        pytest.xfail("\n".join(opened))


def _pin_board(handler):
    handler.put(
        id="pins",
        args={"components": [{"refdes": "A", "pins": [{"name": "1"}, {"name": "2"}]}]},
    )


def test_fork_and_edit_keeps_the_source_head():
    host = MemoryHost()
    records = Mock(spec=["links_for", "tx", "add_link", "live_slug_owner"])
    records.links_for.return_value = []
    records.live_slug_owner.return_value = None
    records.tx.side_effect = lambda: nullcontext(object())
    handler = _handler(host, records)
    _pin_board(handler)
    docs = host.documents()
    before = _revisions(docs)
    handler.put(id="copy", args={"op": "fork", "from": "pins"})
    records.add_link.assert_called_once()
    edge = records.add_link.call_args.kwargs
    assert (edge["src_ref_id"], edge["dst_ref_id"], edge["relation"]) == (
        docs.thing("copy"),
        docs.thing("pins"),
        "derived-from",
    )
    handler.put(
        id="copy", args={"op": "pin_rename", "refdes": "A", "pin": "1", "to": "X"}
    )
    assert {n: docs.revision(n) for n in docs.names("pins/")} == before
    assert (
        docs.read("copy/board.json").json["batch"]["components"][0]["pins"][0]["name"]
        == "X"
    )


def test_recreated_slug_starts_a_new_history():
    host = MemoryHost()
    handler = _handler(host)
    _pin_board(handler)
    docs = host.documents()
    head = docs.read("pins/head.json")
    number = docs.thing("pins")
    handler.delete(id="pins")
    handler.put(id="pins", title="Replacement")
    # The identity of a design of this kind is None: the host revives the
    # thing of the slug, with its number.
    assert docs.thing("pins") == number
    history = handler.get(id="pins", view="history").body.splitlines()
    assert len(history) == 1 and history[0].startswith("1 put ")
    assert docs.read(head.name, head.revision).data == head.data
    assert docs.read("pins/board.json").json["batch"]["components"] == []


@pytest.mark.parametrize(
    "args",
    [
        {
            "op": "pins",
            "refdes": "A",
            "pins": [{"name": "1", "rail": "VDD"}, {"name": "missing"}],
        },
        {"op": "pin_rename", "refdes": "A", "pin": "1", "to": "2"},
        {"op": "pin_side", "net": "missing", "a": "A.1", "b": "A.2", "side": 1},
    ],
)
def test_refused_op_keeps_every_revision(args):
    host = MemoryHost()
    handler = _handler(host)
    _pin_board(handler)
    before = _revisions(host.documents())
    assert op_answer(handler, "pins", ("put", {"args": args})).startswith("REFUSED ")
    assert _revisions(host.documents()) == before


def test_two_pin_renames_compete_for_one_head(monkeypatch):
    host = MemoryHost()
    docs = host.documents()
    winner, loser = _handler(host), _handler(host)
    _pin_board(winner)
    apply = docs.apply
    committed = {}
    args = {"op": "pin_rename", "refdes": "A", "pin": "1"}

    def race(changes):
        monkeypatch.setattr(docs, "apply", apply)
        winner.put(id="pins", args={**args, "to": "W"})
        committed.update(_revisions(docs))
        return apply(changes)

    monkeypatch.setattr(docs, "apply", race)
    assert (
        op_answer(loser, "pins", ("put", {"args": {**args, "to": "L"}}))
        == "REFUSED BadInput: shown snapshot changed; reload"
    )
    assert _revisions(docs) == committed
    assert docs.read("pins/head.json").json["op"] == "pin_rename"


def test_delete_passes_the_reason_to_host_records():
    host = MemoryHost()
    records = Mock(spec=["append_event", "tx"])
    tx = object()
    records.tx.side_effect = lambda: nullcontext(tx)
    handler = _handler(host, records)
    _pin_board(handler)
    number = host.documents().thing("pins")
    handler.delete(id="pins", reason="  superseded  ")
    records.append_event.assert_called_once_with(
        number,
        source="agent",
        event="deleted",
        payload={"reason": "superseded"},
        conn=tx,
    )
    # The kind never writes the thing: the host retires it when the
    # design's board.json is gone.
    assert host.retired(number)


def test_refused_link_constraint_keeps_the_head_and_edges():
    host = MemoryHost()
    case = next(c for c in OPS if c.name == "048-link-serves-remove")
    records = _records(
        case,
        {"catalog": {"availability": []}, "calls": [["link", {"target": "quest:12"}]]},
    )
    handler = _handler(host, records)
    _pin_board(handler)
    before = _revisions(host.documents())
    records.ancestors.return_value = [12]
    with pytest.raises(BadInput, match="'serves' would form a cycle"):
        handler.link(id="pins", target="quest:12", rel="serves")
    records.add_link_or_propose.assert_not_called()
    assert _revisions(host.documents()) == before


def test_stale_review_does_not_queue(monkeypatch):
    host = MemoryHost()
    case = next(c for c in OPS if c.name == "037-review-page")
    records = _records(case, {"catalog": {"availability": []}})
    handler = _handler(host, records)
    _pin_board(handler)
    docs = host.documents()
    apply = docs.apply

    def race(changes):
        monkeypatch.setattr(docs, "apply", apply)
        _handler(host).put(id="pins", title="Revised")
        return apply(changes)

    monkeypatch.setattr(docs, "apply", race)
    with pytest.raises(BadInput, match="shown snapshot changed; reload"):
        handler.put(id="pins", args={"op": "review"})
    assert not host.jobs.queued
    assert docs.read("pins/head.json").json["op"] == "put"
