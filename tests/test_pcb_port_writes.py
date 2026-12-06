"""Coverage of the write cases and their opt-in database recorder."""

import json
import os
import re
from datetime import datetime
from pathlib import Path

import pytest

from precis.errors import BadInput
from precis_pcb import design_ops
from precis_pcb.design_files import write_design
from tests.host_memory import MemoryHost
from tests.port_data import recording
from tests.port_reads import documents_host
from tests.port_writes import (
    WRITE_DIFFERS,
    WRITE_LIVE_ONLY,
    WRITE_OPEN,
    WRITES,
    dump_writes,
    write_answer,
)
from tests.test_pcb_port_reads import _handler, _one_part


def test_every_inline_operation_has_successes_and_a_refusal():
    operations = set(design_ops.OPS) | {"check"}
    # A valid place queues pcb_place. The database handler always refuses
    # route because the operation is retired.
    queued = {"place"}
    refusal_only = {"route"}
    successes = {op: set() for op in operations}
    refusals = {op: set() for op in operations}
    for case in WRITES:
        if case.refused:
            assert len(case.calls) == 1, case.name
        for call in case.calls:
            op = call["args"]["op"]
            (refusals if case.refused else successes)[op].add(case.name)

    for op in operations - queued - refusal_only:
        assert len(successes[op]) >= 2, op
        assert refusals[op], op
    for op in queued:
        assert not successes[op] and not refusals[op], op
    for op in refusal_only:
        assert not successes[op] and len(refusals[op]) == 1, op


def test_case_names_are_unique():
    names = [case.name for case in WRITES]
    assert len(names) == len(set(names))


_OUT = os.environ.get("PRECIS_PCB_WRITES_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_WRITES_OUT to an output directory",
)
def test_the_writes_are_recorded(store):
    dump_writes(store, Path(os.environ["PRECIS_PCB_WRITES_OUT"]))


_RECORDING = recording("writes")


def _contents(root):
    return {
        p.relative_to(root).as_posix(): json.loads(p.read_bytes())
        if p.suffix == ".json"
        else p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
        and "archive" not in p.relative_to(root).parts
        and p.name not in {"head.json", "log.jsonl"}
    }


def _documents(store, slug):
    prefix = slug + "/"
    result = {}
    for name in store.names(prefix):
        key = name.removeprefix(prefix)
        if key in {"head.json", "log.jsonl"} or key.startswith("archive/"):
            continue
        doc = store.read(name)
        result[key] = doc.json if name.endswith(".json") else doc.data
    return result


def _compare(directory, case, *, records=None):
    meta = json.loads((directory / "meta.json").read_bytes())
    slug = meta["slug"]
    assert meta["calls"] == list(case.calls)
    host = documents_host(directory, records=records, folder="before")
    handler = _handler(host, records)
    documents = host.documents()
    head = slug + "/head.json"
    previous = _contents(directory / "before" / slug)
    runs = {}
    times = {}
    for i, call in enumerate(case.calls, 1):
        before = documents.read(head)
        actual = write_answer(handler, slug, call)
        expected = (directory / "answers" / f"{i}.txt").read_bytes().decode()
        after = _contents(directory / "after" / str(i) / slug)
        got = _documents(documents, slug)
        fields = WRITE_DIFFERS.get((case.name, i), set())
        if "new_run" in fields:
            (name,) = after.keys() - previous.keys()
            assert name.startswith("checks/")
            run, at = got[name]["run"], got[name]["at"]
            assert re.fullmatch(r"[a-f0-9]{32}", run)
            assert datetime.fromisoformat(at).tzinfo is not None
            runs[run] = after[name]["run"]
            times[at] = after[name]["at"]
            actual = actual.replace(
                "# check — run " + run[:8], "# check — run " + runs[run][:8], 1
            )
        if "baseline_revisions" in fields:
            # The database hashes table rows. The design revision hashes
            # board, placement and trace, and checks stamp the routes separately.
            pattern = r"(?<= at revision )[0-9a-f]{8}\b"
            assert (
                len(re.findall(pattern, actual))
                == len(re.findall(pattern, expected))
                == 2
            )
            actual, expected = (
                re.sub(pattern, "<revision>", body) for body in (actual, expected)
            )
        if "age" in fields:
            pattern = r"(?<=Z \()\d+(?:s|min|h|d) ago(?=\) — the board is unchanged)"
            actual, expected = (
                re.sub(pattern, "<age>", body) for body in (actual, expected)
            )
        for name, check in got.items():
            if (
                fields & {"new_run", "saved_run"}
                and name.startswith("checks/")
                and check["run"] in runs
            ):
                check["run"] = runs[check["run"]]
                check["at"] = times[check["at"]]
                for finding in check["findings"]:
                    seen = finding["first_seen_at"]
                    finding["first_seen_at"] = times.get(seen, seen)
        if (case.name, i) in WRITE_OPEN:
            assert (actual, got) != (expected, after)
        else:
            assert actual == expected
            assert got == after
        latest = documents.read(head)
        if case.refused:
            assert latest.revision == before.revision
        if after != previous:
            assert latest.json["n"] == before.json["n"] + 1
            assert latest.json["op"] == call["args"]["op"]
        previous = after


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_WRITES_DIR to the recording",
)
@pytest.mark.parametrize(
    "case", [c for c in WRITES if c.name not in WRITE_LIVE_ONLY], ids=lambda c: c.name
)
def test_documents_write_as_the_recording(case):
    _compare(Path(_RECORDING) / case.name, case)


def test_documents_write_as_the_database(store, tmp_path):
    dump_writes(store, tmp_path)
    for case in WRITES:
        _compare(tmp_path / case.name, case, records=store)


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_WRITES_DIR to the recording",
)
@pytest.mark.parametrize(
    ("name", "explicit"), [("001-move-u1-check", False), ("015-rip-check-phase", True)]
)
def test_undo_a_recorded_success(name, explicit):
    case = next(c for c in WRITES if c.name == name)
    root = Path(_RECORDING) / name
    slug = json.loads((root / "meta.json").read_bytes())["slug"]
    host = documents_host(root, folder="before")
    handler = _handler(host)
    docs = host.documents()
    n = docs.read(f"{slug}/head.json").json["n"]
    assert (
        write_answer(handler, slug, case.calls[0])
        == (root / "answers/1.txt").read_text()
    )
    assert _documents(docs, slug) == _contents(root / "after/1" / slug)
    op = case.calls[0]["args"]["op"]
    assert handler.get(id=slug, view="history", args={"limit": 1}).body.startswith(
        f"{n + 1} {op} "
    )
    args = {"op": "undo"}
    if explicit:
        args["to"] = n
    text = handler.put(id=slug, args=args).body
    assert (
        text
        == (f"Went to change {n}." if explicit else f"Undid change {n + 1}.")
        + f" The design is now as it was after change {n}."
    )
    assert _documents(docs, slug) == _contents(root / "before" / slug)
    assert handler.get(id=slug, view="history", args={"limit": 1}).body.startswith(
        f"{n + 2} undo "
    )


def test_losing_writer_leaves_winners_documents_and_head(monkeypatch):
    host = MemoryHost()
    docs = host.documents()
    write_design(docs, _one_part(), expect=None)
    winner, loser = _handler(host), _handler(host)
    apply = docs.apply
    committed = {}

    def revisions():
        return {name: docs.revision(name) for name in docs.names()}

    def race(changes):
        monkeypatch.setattr(docs, "apply", apply)
        winner.put(id="one", args={"op": "profile", "profile": "prototype"})
        committed.update(revisions())
        return apply(changes)

    monkeypatch.setattr(docs, "apply", race)
    assert write_answer(loser, "one", {"args": {"op": "phase", "phase": "fab"}}) == (
        "REFUSED BadInput: shown snapshot changed; reload"
    )
    assert revisions() == committed
    assert docs.read("one/head.json").json["op"] == "profile"


@pytest.mark.parametrize("operation", ["undo", "history"])
def test_history_requires_document_store(operation):
    handler = _handler(None, records=object())
    with pytest.raises(BadInput) as exc:
        if operation == "undo":
            handler.put(id="one", args={"op": "undo"})
        else:
            handler.get(id="one", view="history")
    assert (
        exc.value.cause
        == "Earlier states are kept only for a design in a document store."
    )
