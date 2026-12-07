"""Design versions, their operation log, and restoring an earlier version."""

from datetime import datetime

import pytest
from mcp_dispatch_store import ANY, DirectoryStore, RevisionConflict

from precis.errors import BadInput
from precis_pcb import design_ops
from precis_pcb.design_files import load_design, write_design
from tests.host_memory import MemoryHost
from tests.test_pcb_design_ops import SLUG, _design

NAME = SLUG + "/design.json"
LOG = SLUG + "/log.jsonl"


@pytest.fixture
def store():
    return MemoryHost(by="editor").documents()


def move(store, x):
    return design_ops.run(store, SLUG, {"op": "move", "refdes": "R3", "x": x})


@pytest.mark.parametrize(
    "old_log",
    [
        b"",
        b' { "op" : "import" }\n\n',
        b'{"op":"import"}',
        b'{"op":"import","turn":"legacy-chat-token"}\n',
    ],
)
def test_existing_log_bytes_survive(store, tmp_path, old_log):
    for documents in (store, DirectoryStore(tmp_path)):
        write_design(documents, _design(), expect=None)
        documents.write_bytes(LOG, old_log, expect=ANY)
        for x in (21, 20):
            move(documents, x)
        assert documents.read_bytes(LOG).startswith(old_log)
        log = load_design(documents, SLUG).log
        if b"legacy-chat-token" in old_log:
            assert log[0]["turn"] == "legacy-chat-token"
            assert "legacy-chat-token" not in design_ops.history(documents, SLUG)
        assert all("turn" not in row for row in log[-2:])
        ops = [row["op"] for row in log]
        assert ops == (["import"] if old_log else []) + ["move", "move"]


def test_undo_restores_every_member_and_keeps_side_documents(store):
    design = _design()
    design.trace = {"frames": [{"key": "original"}]}
    design.script = "# original\n"
    design.parts = {"parts": {}, "missing": []}
    design.footprints = {"footprints": {}}
    design.routes = {"for": design.revision(), "routes": {}, "copper": [], "planes": []}
    initial = write_design(store, design, expect=None)
    original = store.read(NAME)
    design.script = design.trace = design.footprints = design.parts = design.routes = (
        None
    )
    design.title = "Revised board"
    design.poses["R3"]["x"] = 21
    revised = write_design(store, design, expect=initial, op="move")
    versions = store.versions(NAME)
    design_ops.run(store, SLUG, {"op": "check"})
    design = load_design(store, SLUG)
    design.notes.append({"name": "n", "kind": "note", "body": "Keep this"})
    design.snapshots.append({"content_hash": "sample", "pins": []})
    design.order = {"jlc_order": {}}
    write_design(store, design, expect=revised, op="note")
    side = {n: store.read(n) for n in store.names() if n not in (NAME, LOG)}
    assert len(versions) == 2 and store.versions(NAME) == versions
    done = design_ops.undo(store, SLUG)
    assert (done.before, done.after) == (revised, initial)
    assert store.read(NAME) == original
    assert {n: store.read(n) for n in side} == side
    assert [v.revision for v in store.versions(NAME)] == [
        original.revision,
        versions[0].revision,
        original.revision,
    ]
    log = load_design(store, SLUG).log
    assert [r["op"] for r in log] == ["put", "move", "check", "note", "undo"]
    assert log[-1] == dict(
        op="undo",
        at=log[-1]["at"],
        before=revised,
        after=initial,
        version=original.revision,
        check_stamps={design.checks[-1]["run"]: [revised, None]},
    )
    assert datetime.fromisoformat(log[-1]["at"]).tzinfo is not None
    assert "version" not in log[2] and "version" not in log[3]
    rows = design_ops.history(store, SLUG).splitlines()
    assert [r.split()[:2] for r in rows] == [["3", "undo"], ["2", "move"], ["1", "put"]]
    assert all("editor" in row for row in rows) and all("turn" not in r for r in log)
    assert design_ops.history(store, SLUG, limit=1) == rows[0]
    with pytest.raises(BadInput, match="already as after change 1"):
        design_ops.undo(store, SLUG, to=1)
    with pytest.raises(BadInput, match="1 through 3"):
        design_ops.undo(store, SLUG, to=0)
    assert design_ops.undo(store, SLUG, to=2).after == revised


def test_route_only_versions_and_racing_undo(store, monkeypatch):
    revision = write_design(store, _design(), expect=None)
    design_ops.run(store, SLUG, {"op": "route"})
    assert load_design(store, SLUG).revision() == revision
    apply = store.apply

    def race(changes):
        monkeypatch.setattr(store, "apply", apply)
        design_ops.undo(store, SLUG)
        return apply(changes)

    monkeypatch.setattr(store, "apply", race)
    with pytest.raises(RevisionConflict):
        design_ops.undo(store, SLUG)
    assert "routes" not in store.read_json(NAME)
    assert len(store.versions(NAME)) == 3
    assert design_ops.undo(store, SLUG, to=2).after == revision
    assert "routes" in store.read_json(NAME)


def test_directory_history_and_refused_undo(tmp_path):
    store = DirectoryStore(tmp_path)
    write_design(store, _design(), expect=None)
    move(store, 21)
    assert [row["op"] for row in load_design(store, SLUG).log] == ["put", "move"]
    row, message = design_ops.history(store, SLUG).splitlines()
    assert (
        row.startswith("1 move ") and message == "This store keeps no earlier states."
    )
    before = store.read(LOG)
    with pytest.raises(BadInput, match="store keeps no earlier states"):
        design_ops.undo(store, SLUG)
    assert store.read(LOG) == before


def test_version_written_directly_can_be_restored(store):
    design = _design()
    store.write_json(NAME, design.document(), expect=None)
    assert design_ops.history(store, SLUG).startswith("1 write ")
    with pytest.raises(BadInput, match="Nothing to undo"):
        design_ops.undo(store, SLUG)
    move(store, 21)
    assert design_ops.undo(store, SLUG).after == design.revision()
