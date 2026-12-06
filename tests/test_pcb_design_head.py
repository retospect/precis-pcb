"""Linked design heads, their history and restoring the documents they name."""

from datetime import UTC, datetime, timedelta

import pytest

from precis.errors import BadInput
from precis_pcb import design_ops
from precis_pcb.design_files import (
    HEAD,
    DesignError,
    load_design,
    round_trip,
    validate,
    write_design,
)
from precis_pcb.docstore import (
    ANY,
    Delete,
    DirectoryStore,
    MemoryStore,
    Restore,
    RevisionConflict,
    Write,
)
from tests.test_pcb_design_ops import SLUG, _design

START = datetime(2026, 1, 1, tzinfo=UTC)
PREFIX = SLUG + "/"
NAME = PREFIX + HEAD


@pytest.fixture
def store():
    ticks = iter(range(100))
    return MemoryStore(
        by="editor", clock=lambda: START + timedelta(seconds=next(ticks))
    )


def move(store, x):
    return design_ops.run(store, SLUG, {"op": "move", "refdes": "R3", "x": x})


def head(store):
    return store.read_json(NAME)


def revisions(store):
    return {name: store.revision(name) for name in store.names()}


def test_heads_name_every_document_and_rebuild_an_earlier_design(store):
    design = _design()
    design.script = "# board\n"
    design.footprints = {"footprints": {}}
    design.parts = {"parts": {}, "missing": []}
    design.order = {"jlc_order": {"qty": 2}}
    design.notes = [{"name": "n1", "body": "Pin 1", "kind": "note"}]
    design.snapshots = [{"content_hash": "sample", "pins": []}]
    states = []
    previous = None
    for n, op in enumerate(("put", "move", "route"), 1):
        if op == "put":
            write_design(store, design, expect=None)
        elif op == "move":
            move(store, 21)
        else:
            design_ops.run(store, SLUG, {"op": op})
        current = load_design(store, SLUG)
        documents = {
            name.removeprefix(PREFIX): digest
            for name, digest in revisions(store).items()
            if name != NAME and not name.startswith(PREFIX + "snapshots/")
        }
        assert current.head == {
            "form": 1,
            "n": n,
            "op": op,
            "state": n,
            "previous": previous,
            "revision": current.revision(),
            "documents": documents,
            "checks": 0,
            "snapshots": 1,
        }
        previous = store.revision(NAME)
        assert current.stored[HEAD] == previous
        states.append((previous, current))
    for revision, expected in states:
        earlier = store.read(NAME, revision).json
        copy = MemoryStore()
        for local, digest in earlier["documents"].items():
            doc = store.read(PREFIX + local, digest)
            if doc.name.endswith(".json"):
                copy.write_json(doc.name, doc.json, expect=None)
            else:
                copy.write_bytes(doc.name, doc.data, expect=None)
        for n in range(1, earlier["snapshots"] + 1):
            name = PREFIX + f"snapshots/{n:04d}.json"
            copy.write_json(name, store.read_json(name), expect=None)
        restored = load_design(copy, SLUG)
        assert restored.head is None and restored == expected
        assert round_trip(expected).head is None


@pytest.mark.parametrize(
    "old_log", [b"", b' { "op" : "import" }\n\n', b'{"op":"import"}']
)
def test_existing_log_bytes_survive(store, tmp_path, old_log):
    for documents in (store, DirectoryStore(tmp_path)):
        write_design(documents, _design(), expect=None)
        documents.write_bytes(PREFIX + "log.jsonl", old_log, expect=None)
        for x in (21, 20):
            move(documents, x)
        raw = documents.read_bytes(PREFIX + "log.jsonl")
        assert raw.startswith(old_log)
        if documents.history:
            assert raw == old_log
        else:
            ops = [row["op"] for row in load_design(documents, SLUG).log]
            assert ops == (["import"] if old_log else []) + ["move", "move"]


def test_repeated_undo_target_and_a_new_change(store):
    a = write_design(store, _design(), expect=None)
    original = head(store)["documents"]
    b = move(store, 21).after
    c = move(store, 20).after
    previous = store.revision(NAME)
    undone = design_ops.run(store, SLUG, {"op": "undo"})
    assert (undone.before, undone.after) == (c, b)
    assert "Undid change 3" in undone.text and "after change 2" in undone.text
    assert head(store)["n"] == 4 and head(store)["state"] == 2
    assert head(store)["op"] == "undo" and head(store)["previous"] == previous
    assert design_ops.undo(store, SLUG).after == a
    assert head(store)["documents"] == original
    assert all(
        store.revision(PREFIX + name) == digest for name, digest in original.items()
    )
    before = revisions(store)
    with pytest.raises(BadInput, match="othing to undo"):
        design_ops.undo(store, SLUG)
    with pytest.raises(BadInput, match="already as after change 1"):
        design_ops.undo(store, SLUG, to=1)
    with pytest.raises(BadInput, match="1 through 5"):
        design_ops.undo(store, SLUG, to=0)
    assert revisions(store) == before
    assert design_ops.undo(store, SLUG, to=3).after == c
    assert head(store)["state"] == 3
    assert design_ops.undo(store, SLUG).after == b
    assert design_ops.undo(store, SLUG, to=3).after == c
    assert design_ops.undo(store, SLUG, to=4).after == b
    assert head(store)["state"] == 2
    d = move(store, 19)
    assert head(store)["state"] == head(store)["n"] == 10
    back = design_ops.undo(store, SLUG)
    assert (back.before, back.after) == (d.after, b)
    assert head(store)["state"] == 2
    assert store.versions(PREFIX + "log.jsonl") == []


def test_undo_skips_a_check_and_keeps_notes_and_order(store):
    a = write_design(store, _design(), expect=None)
    b = move(store, 21).after
    design_ops.run(store, SLUG, {"op": "check"})
    assert head(store)["state"] == 2 and head(store)["checks"] == 1
    check = PREFIX + "checks/0001.json"
    saved = store.read(check)
    c = move(store, 20).after
    design = load_design(store, SLUG)
    design.notes.append({"name": "n", "kind": "note", "body": "Keep this"})
    design.order = {"jlc_order": {}}
    write_design(store, design, expect=c, op="note")
    notes = head(store)["documents"]["notes.jsonl"]
    order = head(store)["documents"]["order.json"]
    assert head(store)["state"] == 4
    undone = design_ops.undo(store, SLUG)
    assert (undone.before, undone.after) == (c, b)
    assert head(store)["state"] == 2 and head(store)["checks"] == 1
    assert (
        head(store)["documents"]["notes.jsonl"]
        == store.revision(PREFIX + "notes.jsonl")
        == notes
    )
    assert (
        head(store)["documents"]["order.json"]
        == store.revision(PREFIX + "order.json")
        == order
    )
    assert store.read(check) == saved and len(store.versions(check)) == 1

    rows = design_ops.run(store, SLUG, {"op": "history"}).text.splitlines()
    for row, n, op, revision in zip(
        rows,
        range(6, 0, -1),
        ("undo", "note", "move", "check", "move", "put"),
        (b, c, c, b, b, a),
        strict=True,
    ):
        assert row.startswith(
            f"{n} {op} {(START + timedelta(seconds=n - 1)).isoformat()} editor {revision[:12]}"
        )
        assert ("no design document changed" in row) == (op in ("check", "note"))
        assert ("* current state" in row) == (n == 2)
    assert design_ops.history(store, SLUG, limit=2).splitlines() == rows[:2]


def test_undo_restores_all_design_documents(store):
    design = _design()
    design.script = "# original\n"
    design.board.setdefault("meta", {})["generated"] = {"trace": {"root": "original"}}
    design.trace = {"frames": [{"key": "original"}]}
    design.parts = {"parts": {}, "missing": []}
    design.footprints = {"footprints": {}}
    design.routes = {"for": design.revision(), "routes": {}, "copper": [], "planes": []}
    before = write_design(store, design, expect=None)
    original = head(store)["documents"]
    assert original["trace.json"] == store.revision(PREFIX + "trace.json")
    design.board["meta"]["generated"]["trace"]["root"] = "revised"
    design.trace = {"frames": [{"key": "revised"}]}
    design.title = "Revised board"
    design.poses["R3"]["x"] = 21
    design.script = "# revised\n"
    design.parts = design.footprints = design.routes = None
    changed = write_design(store, design, expect=before)
    done = design_ops.undo(store, SLUG)
    assert (done.before, done.after) == (changed, before)
    assert head(store)["documents"] == original
    assert {name: store.revision(PREFIX + name) for name in original} == original
    assert head(store)["n"] == 3 and head(store)["state"] == 1
    restored = load_design(store, SLUG)
    assert restored.revision() == before
    assert restored.board["meta"]["generated"]["trace"]["root"] == "original"
    assert restored.trace == {"frames": [{"key": "original"}]}


def test_route_removed_and_restored_in_one_unit(store, monkeypatch):
    a = write_design(store, _design(), expect=None)
    design_ops.run(store, SLUG, {"op": "route"})
    routes = PREFIX + "routes.json"
    routed = store.revision(routes)
    apply = store.apply
    units = []

    def record(changes):
        units.append(list(changes))
        return apply(units[-1])

    monkeypatch.setattr(store, "apply", record)
    before = store.revision(NAME)
    assert design_ops.undo(store, SLUG).after == a
    assert units == [
        [Delete(routes, expect=routed), Write(NAME, head(store), expect=before)]
    ]
    assert (
        store.revision(routes) is None and "routes.json" not in head(store)["documents"]
    )
    before = store.revision(NAME)
    assert design_ops.undo(store, SLUG, to=2).after == a
    assert units[1:] == [
        [Restore(routes, routed, expect=None), Write(NAME, head(store), expect=before)]
    ]
    assert store.revision(routes) == routed and head(store)["state"] == 2


@pytest.mark.parametrize("has_placement", [True, False])
def test_first_change_of_an_import_and_undo_to_base(store, has_placement):
    design = _design()
    design.trace = {"schema": 3, "frames": []}
    write_design(store, design, expect=None)
    store.delete(NAME, expect=ANY)
    if not has_placement:
        store.delete(PREFIX + "placement.json", expect=ANY)
    imported = load_design(store, SLUG)
    assert imported.head is None
    assert design_ops.history(store, SLUG) == f"No change is recorded yet for {SLUG}."
    with pytest.raises(BadInput, match="othing to undo"):
        design_ops.undo(store, SLUG)
    design_ops.run(store, SLUG, {"op": "phase", "phase": "placed"})
    assert head(store)["base"] == imported.stored
    assert (
        head(store)["n"] == head(store)["state"] == 1
        and head(store)["previous"] is None
    )
    assert len(design_ops.history(store, SLUG).splitlines()) == 1
    for to in (None, 0):
        assert design_ops.undo(store, SLUG, to=to).after == imported.revision()
        assert load_design(store, SLUG) == imported
        assert head(store)["state"] == 0 and "base" not in head(store)
        assert design_ops.history(store, SLUG).endswith(
            "* The design is as it was before change 1."
        )
        with pytest.raises(BadInput, match="othing to undo"):
            design_ops.undo(store, SLUG)
        design_ops.undo(store, SLUG, to=1)


def test_import_can_start_with_a_change_to_no_design_document(store):
    write_design(store, _design(), expect=None)
    store.delete(NAME, expect=ANY)
    design_ops.run(store, SLUG, {"op": "check"})
    assert head(store)["n"] == 1 and head(store)["state"] == 0
    assert "no design document changed" in design_ops.history(store, SLUG)


def test_stale_writer_and_racing_undo_change_nothing(store, monkeypatch):
    write_design(store, _design(), expect=None)
    move(store, 21)
    a = load_design(store, SLUG)
    b = load_design(store, SLUG)
    write_design(store, a, expect=a.revision())
    committed = revisions(store)
    b.title = "Other title"
    with pytest.raises(RevisionConflict, match="head.json"):
        write_design(store, b, expect=a.revision())
    assert revisions(store) == committed

    apply = store.apply

    def race(changes):
        monkeypatch.setattr(store, "apply", apply)
        write_design(store, a, expect=a.revision())
        committed.update(revisions(store))
        return apply(changes)

    monkeypatch.setattr(store, "apply", race)
    with pytest.raises(RevisionConflict, match="head.json"):
        design_ops.undo(store, SLUG)
    assert revisions(store) == committed and head(store)["n"] == 4


def test_two_undos_removing_the_same_routes_conflict(store, monkeypatch):
    write_design(store, _design(), expect=None)
    design_ops.run(store, SLUG, {"op": "route"})
    apply = store.apply

    def race(changes):
        monkeypatch.setattr(store, "apply", apply)
        design_ops.undo(store, SLUG)
        return apply(changes)

    monkeypatch.setattr(store, "apply", race)
    with pytest.raises(RevisionConflict):
        design_ops.undo(store, SLUG)
    assert head(store)["n"] == 3 and head(store)["state"] == 1
    assert store.revision(PREFIX + "routes.json") is None


def test_directory_history_and_refused_undo(tmp_path):
    store = DirectoryStore(tmp_path)
    write_design(store, _design(), expect=None)
    b = move(store, 21)
    assert (tmp_path / NAME).is_file()
    assert head(store)["n"] == 2
    rows = design_ops.history(store, SLUG).splitlines()
    assert rows == [
        f"2 move {store.versions(NAME)[0].at.isoformat()} {b.after[:12]} * current state",
        "This store keeps no earlier states.",
    ]
    assert len(load_design(store, SLUG).log) == 1
    before = revisions(store)
    with pytest.raises(BadInput, match="store keeps no earlier states"):
        design_ops.undo(store, SLUG)
    assert revisions(store) == before


def test_head_schema_and_loader(store):
    write_design(store, _design(), expect=None)
    broken = head(store)
    assert "turn" not in broken
    validate(broken, "head")
    validate({**broken, "op": "move", "turn": "pcb-design-chat-board~0"}, "head")
    broken["documents"]["log.jsonl"] = "0" * 64
    with pytest.raises(DesignError, match="log.jsonl"):
        validate(broken, "head")
    store.write_json(NAME, broken, expect=ANY)
    with pytest.raises(DesignError, match="head.json.documents"):
        load_design(store, SLUG)
    del broken["documents"]["log.jsonl"]
    for change in (
        {"state": 2},
        {"n": 0},
        {"checks": -1},
        {"snapshots": -1},
        {"previous": "0" * 64},
        {"n": 2, "previous": "0" * 64, "base": broken["documents"]},
    ):
        with pytest.raises(DesignError):
            validate({**broken, **change}, "head")
