"""A pcb design as named documents: the form, its loader and its writer.

No database and no precis: the two modules under test import neither
(``test_the_two_modules_load_nothing_of_precis``). The worked design
``examples/designs/blinky`` is checked against what makes it.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from precis_pcb import design_files
from precis_pcb.design_files import (
    BATCH_KEYS,
    FORM,
    POSE_KEYS,
    Design,
    DesignError,
    content_hash,
    design_from_batch,
    design_from_script,
    design_revision,
    join_batch,
    list_designs,
    load_design,
    remove_design,
    round_trip,
    split_batch,
    validate,
    write_archive,
    write_design,
)
from precis_pcb.docstore import (
    ANY,
    Delete,
    DirectoryStore,
    Document,
    DocumentStore,
    MemoryStore,
    RevisionConflict,
    Write,
    canonical_json,
)
from tests.workspaces._script import load_module

ROOT = Path(__file__).resolve().parents[1]
NANO = ROOT / "examples/boards/nano/main.py"
BLINKY = ROOT / "examples/boards/blinky_led/main.py"
DESIGNS = ROOT / "examples/designs"


@pytest.fixture(params=["memory", "directory"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> DocumentStore:
    if request.param == "memory":
        return MemoryStore()
    return DirectoryStore(tmp_path / "designs", create=True)


def _batch(script: Path) -> dict[str, Any]:
    return load_module(script, f"script_{script.parent.name}").build().to_batch()


def _blinky() -> Design:
    return design_from_batch("blinky", "Blinky", _batch(BLINKY))


def _routed(design: Design) -> Design:
    """The design with a routes document and a check of it, both current."""
    design.routes = {
        "for": design.revision(),
        "routes": {"LED_A": {"status": "realized"}},
        "copper": [{"ctype": "track", "layer": "F.Cu", "net": "LED_A"}],
        "planes": [],
    }
    design.checks = [
        {
            "for": design.revision(),
            "routes": content_hash(design.routes_document()),
            "run": "r1",
            "phase": "routed",
            "findings": [],
        }
    ]
    return design


# --- the batch and its two halves ----------------------------------------------


@pytest.mark.parametrize("script", [BLINKY, NANO], ids=["blinky", "nano"])
def test_split_and_join_are_inverse(script: Path) -> None:
    batch = _batch(script)
    before = copy.deepcopy(batch)
    board, poses = split_batch(batch)
    assert batch == before, "split_batch changed its input"
    assert set(board) <= set(BATCH_KEYS)
    assert not any(set(row) & set(POSE_KEYS) for row in board["components"])
    assert all(set(pose) <= set(POSE_KEYS) for pose in poses.values())
    assert join_batch(board, poses) == batch


def test_blinky_has_a_pose_for_each_part() -> None:
    _, poses = split_batch(_batch(BLINKY))
    assert poses == {
        "R1": {"x": 6.0, "y": 7.5, "rot": 0.0, "layer": "top", "fixed": "both"},
        "D1": {"x": 14.0, "y": 7.5, "rot": 0.0, "layer": "top", "fixed": "both"},
    }


def test_part_and_net_maker_bindings_round_trip(store: DocumentStore) -> None:
    design = _blinky()
    design.board["components"][0]["frame"] = 0
    design.board["nets"][0].setdefault("meta", {})["frame"] = 5
    write_design(store, design, expect=None)
    loaded = load_design(store, design.slug)
    assert loaded.batch() == design.batch()
    components = store.read_json(f"{design.slug}/board.json")["batch"]["components"]
    assert loaded.board["nets"][0]["meta"]["frame"] == 5
    assert components[0]["frame"] == 0
    assert "frame" not in components[1]
    loaded.board["components"][0]["frame"] = []
    with pytest.raises(DesignError, match=r"components\[0\].frame"):
        write_design(store, loaded, expect=design.revision())


def test_a_pose_without_its_component_is_refused() -> None:
    board, poses = split_batch(_batch(BLINKY))
    with pytest.raises(DesignError, match=r"placement\.json has a pose for \['U9'\]"):
        join_batch(board, {**poses, "U9": {"x": 1.0, "y": 1.0}})


# --- through a store and back --------------------------------------------------


def test_the_nano_board_round_trips(store: DocumentStore) -> None:
    """86 components, 64 nets and six catalogue footprints, through both
    stores: the batch that comes back is the batch the script gave."""
    batch = _batch(NANO)
    design = design_from_script(NANO)
    assert design.slug == "nano-usb-pd-test"
    revision = write_design(store, design, expect=None)
    assert store.names() == [
        "nano-usb-pd-test/board.json",
        "nano-usb-pd-test/footprints.json",
        "nano-usb-pd-test/head.json",
        "nano-usb-pd-test/main.py",
        "nano-usb-pd-test/placement.json",
    ]
    loaded = load_design(store, design.slug)
    assert loaded == design
    assert canonical_json(loaded.batch()) == canonical_json(batch)
    assert loaded.script == NANO.read_text(encoding="utf-8")
    assert sorted(loaded.footprints["footprints"]) == [
        "C14877", "C165948", "C2678061", "C44377", "C621942", "C919581",
    ]  # fmt: skip
    assert revision == loaded.revision()
    assert list_designs(store) == ["nano-usb-pd-test"]


def test_optional_trace_round_trips_and_changes_the_revision(
    store: DocumentStore,
) -> None:
    design = _blinky()
    path = "blinky/trace.json"
    before = write_design(store, design, expect=None)
    assert path not in store.names()
    assert load_design(store, design.slug).trace is None

    design.trace = {"schema": 3, "run": {"workspace": "blinky"}, "frames": []}
    traced = write_design(store, design, expect=before)
    assert traced == design.revision() != before
    assert store.read_json("blinky/head.json")["state"] == 2
    assert store.read_json(path) == design.trace
    assert round_trip(design) == load_design(store, design.slug) == design

    design.trace = None
    assert write_design(store, design, expect=traced) == before
    assert path not in store.names()


@pytest.mark.parametrize(
    "row", [{"status": "realized", "note": "one pin"}, {"status": "realized"}]
)
def test_optional_route_note_round_trips(row):
    design = _routed(_blinky())
    design.routes["routes"]["LED_A"] = row
    assert round_trip(design).routes["routes"]["LED_A"] == row


def test_every_document_round_trips(store: DocumentStore) -> None:
    design = _blinky()
    design.script = "import precis_geom.pcb as pcb\n"
    design.fixed_copper = [{"ctype": "track", "layer": "F.Cu", "net": "VIN"}]
    design.phase = "routed"
    design.last_place = {"score": 1.5}
    design.fold_lines = [{"axis": "y", "at": 7.5}]
    design.board_meta = {"process": "flex-2l"}
    design.order = {"jlc_order": {"batch": "B1", "qty": 5}}
    _routed(design)
    design.snapshots = [{"content_hash": "abc", "pins": [["R1.1", "VIN"]], "at": None}]
    design.notes = [{"name": "n1", "kind": "question", "body": "é?\nsecond line"}]
    design.log = [{"op": "put", "at": None, "before": None, "after": design.revision()}]
    write_design(store, design, expect=ANY)
    assert store.names("blinky/") == [
        "blinky/board.json",
        "blinky/checks/0001.json",
        "blinky/head.json",
        "blinky/log.jsonl",
        "blinky/main.py",
        "blinky/notes.jsonl",
        "blinky/order.json",
        "blinky/placement.json",
        "blinky/routes.json",
        "blinky/snapshots/0001.json",
    ]
    loaded = load_design(store, "blinky")
    assert loaded == design
    assert loaded.stale() == []
    assert store.read_json("blinky/board.json")["fold_lines"] == design.fold_lines
    assert store.read_json("blinky/order.json") == {
        "form": FORM,
        "jlc_order": {"batch": "B1", "qty": 5},
    }
    # One note per line, however many lines its body has.
    assert store.read_bytes("blinky/notes.jsonl").count(b"\n") == 1
    assert store.read_json("blinky/board.json")["form"] == FORM
    assert store.read_json("blinky/board.json")["phase"] == "routed"
    assert store.read_json("blinky/placement.json")["last_place"] == {"score": 1.5}


def test_fold_lines_are_of_the_revision_and_the_order_is_not(
    store: DocumentStore,
) -> None:
    design = _blinky()
    plain = write_design(store, design, expect=ANY)
    assert "fold_lines" not in store.read_json("blinky/board.json")

    design.order = {"jlc_order": {"batch": "B1"}}
    assert write_design(store, design, expect=plain) == plain
    assert load_design(store, "blinky").order == {"jlc_order": {"batch": "B1"}}

    design.fold_lines = [{"axis": "y", "at": 7.5}]
    folded = write_design(store, design, expect=plain)
    assert folded != plain

    design.board_meta = {"process": "flex-2l"}
    processed = write_design(store, design, expect=folded)
    assert processed != folded
    assert load_design(store, "blinky").board_meta == {"process": "flex-2l"}
    design.board_meta = None
    assert write_design(store, design, expect=processed) == folded

    # An order that is withdrawn takes its document with it.
    design.order = None
    assert write_design(store, design, expect=folded) == folded
    assert "blinky/order.json" not in store.names()
    with pytest.raises(DesignError, match=r"order\.json: 'jlc_order' is missing"):
        design.order = {"batch": "B1"}
        write_design(store, design, expect=ANY)


def test_the_archive_is_kept_and_not_read(store: DocumentStore) -> None:
    design = _blinky()
    revision = write_design(store, design, expect=ANY)
    written = write_archive(
        store,
        "blinky",
        {
            "rows/pcb_nets.json": {"table": "pcb_nets", "rows": [{"net_id": 1}]},
            "ref.json": {"ref": {"slug": "blinky"}},
        },
        expect=None,
    )
    assert written == ["blinky/archive/ref.json", "blinky/archive/rows/pcb_nets.json"]
    assert store.read_json("blinky/archive/ref.json") == {
        "form": FORM,
        "ref": {"slug": "blinky"},
    }
    # Not read, not of the revision, and a write of the design leaves it.
    assert load_design(store, "blinky") == design
    assert load_design(store, "blinky").revision() == revision
    design.title = "Blinky, again"
    write_design(store, design, expect=revision)
    assert set(written) <= set(store.names())
    assert list_designs(store) == ["blinky"]

    # What cannot be archived is refused before anything is changed.
    for name, content, says in (
        ("ref.json", {"form": 2}, r"archive/ref\.json\.form: must be 1, is 2"),
        ("notes.txt", {}, r"archive/notes\.txt: .* ends in \.json"),
    ):
        with pytest.raises(DesignError, match=says):
            write_archive(store, "blinky", {name: content}, expect=ANY)
        assert set(written) <= set(store.names())

    # expect=None: there must be no archive yet. An archive has no revision.
    for documents in ({"ref.json": {"ref": {}}}, {"other.json": {"ref": {}}}, {}):
        with pytest.raises(RevisionConflict, match=r"blinky/archive/"):
            write_archive(store, "blinky", documents, expect=None)
        assert store.names("blinky/archive/") == written
    with pytest.raises(TypeError, match="an archive has no revision"):
        write_archive(store, "blinky", {}, expect=revision)

    # The archive is replaced whole.
    assert write_archive(store, "blinky", {"ref.json": {"ref": {}}}, expect=ANY) == [
        "blinky/archive/ref.json"
    ]
    assert store.names("blinky/archive/") == ["blinky/archive/ref.json"]
    assert write_archive(store, "blinky", {}, expect=ANY) == []
    assert store.names("blinky/") == [
        "blinky/board.json",
        "blinky/head.json",
        "blinky/placement.json",
    ]


def test_round_trip_proves_a_design_in_memory() -> None:
    design = _routed(_blinky())
    design.notes = [{"name": "n1", "kind": "question", "body": "?"}]
    back = round_trip(design)
    assert back == design and back is not design
    # The trial store is gone: neither design is stored anywhere by it.
    assert back.stored is None and design.stored is None
    # A tuple is a list in JSON: the same value, so it survives.
    design.fixed_copper = [{"ctype": "track", "points": ((0, 0), (1, 0))}]
    assert round_trip(design).fixed_copper == [
        {"ctype": "track", "points": [[0, 0], [1, 0]]}
    ]
    # `form` is the document's key, not the check's: it does not come back.
    design.checks[0]["form"] = FORM
    with pytest.raises(DesignError, match="blinky: checks does not survive"):
        round_trip(design)
    # What the schema refuses is refused here, before any store is written.
    del design.checks[0]["form"]
    design.notes.append({"name": "n2", "kind": "question"})
    with pytest.raises(DesignError, match=r"notes\.jsonl:2"):
        round_trip(design)


def test_the_two_stores_hold_the_same_documents(tmp_path: Path) -> None:
    design = _routed(_blinky())
    memory, directory = MemoryStore(), DirectoryStore(tmp_path)
    assert write_design(memory, design, expect=ANY) == write_design(
        directory, design, expect=ANY
    )
    assert memory.names() == directory.names()
    for name in memory.names():
        if name.endswith(".json"):
            assert memory.read_json(name) == directory.read_json(name)
        else:
            assert memory.read_bytes(name) == directory.read_bytes(name)
    assert load_design(memory, "blinky") == load_design(directory, "blinky")


def test_write_removes_its_own_documents_and_no_others(store: DocumentStore) -> None:
    design = _routed(_blinky())
    design.checks.append({**design.checks[0], "run": "r2"})
    design.notes = [{"name": "n", "kind": "question", "body": "?"}]
    write_design(store, design, expect=ANY)
    store.write_bytes("blinky/out/gerbers.zip", b"PK", expect=None)
    store.write_bytes("blinky/readme.txt", b"mine\n", expect=None)
    store.write_json("blinky/checks/scratch.json", {"mine": True}, expect=None)
    store.write_json("other/board.json", {"not": "touched"}, expect=None)

    design.routes, design.notes = None, []
    design.checks = design.checks[:1]
    for expect in (ANY, design.revision()):
        write_design(store, design, expect=expect)
        assert store.names() == [
            "blinky/board.json",
            "blinky/checks/0001.json",
            "blinky/checks/scratch.json",
            "blinky/head.json",
            "blinky/out/gerbers.zip",
            "blinky/placement.json",
            "blinky/readme.txt",
            "other/board.json",
        ]


def test_a_design_is_removed_and_its_archive_stays(store: DocumentStore) -> None:
    design = _routed(_blinky())
    design.trace = {"schema": 3, "frames": []}
    design.notes = [{"name": "n", "kind": "question", "body": "?"}]
    design.log = [{"op": "move", "at": "2026-12-05T10:00:00+00:00"}]
    revision = write_design(store, design, expect=ANY)
    write_archive(store, "blinky", {"ref.json": {"ref": {"id": 7}}}, expect=None)
    store.write_bytes("blinky/out/gerbers.zip", b"PK", expect=None)
    store.write_json("blinky/checks/scratch.json", {"mine": True}, expect=None)
    write_design(
        store, design_from_batch("other", "Other", _batch(BLINKY)), expect=None
    )
    before = store.names()

    # Not at the revision that is expected: nothing is removed.
    with pytest.raises(RevisionConflict, match=r"blinky/board\.json"):
        remove_design(store, "blinky", expect="0" * 64)
    with pytest.raises(TypeError, match="a design revision or ANY"):
        remove_design(store, "blinky", expect=None)
    assert store.names() == before

    removed = remove_design(store, "blinky", expect=revision)
    # board.json first: from then on there is no such design.
    assert removed[:2] == ["blinky/board.json", "blinky/placement.json"]
    assert sorted(removed) == [
        "blinky/board.json",
        "blinky/checks/0001.json",
        "blinky/head.json",
        "blinky/log.jsonl",
        "blinky/notes.jsonl",
        "blinky/placement.json",
        "blinky/routes.json",
        "blinky/trace.json",
    ]
    assert list_designs(store) == ["other"]
    assert store.names("blinky/") == [
        "blinky/archive/ref.json",
        "blinky/checks/scratch.json",
        "blinky/out/gerbers.zip",
    ]
    assert remove_design(store, "blinky", expect=ANY) == []
    # What a removal left that died on the way goes with the next.
    store.write_json("blinky/routes.json", {"form": FORM}, expect=None)
    assert remove_design(store, "blinky", expect=ANY) == ["blinky/routes.json"]
    with pytest.raises(RevisionConflict):
        remove_design(store, "blinky", expect=revision)


def test_no_such_design(store: DocumentStore) -> None:
    assert list_designs(store) == []
    with pytest.raises(
        DesignError, match=r"no design 'nope': there is no nope/board\.json"
    ):
        load_design(store, "nope")
    for bad in ("a/b", "..", "", ".x"):
        with pytest.raises(DesignError, match="design name"):
            load_design(store, bad)


# --- the revision ----------------------------------------------------------------


def test_the_revision_is_of_board_and_placement(store: DocumentStore) -> None:
    design = _blinky()
    revision = write_design(store, design, expect=ANY)
    assert revision == design_revision(
        store.read_json("blinky/board.json"), store.read_json("blinky/placement.json")
    )

    # Derived documents, notes and the log do not change it.
    _routed(design)
    design.notes = [{"name": "n", "kind": "question", "body": "?"}]
    design.log = [{"op": "route"}]
    assert write_design(store, design, expect=revision) == revision

    # A pose, a fixed copper row, the placer's summary, the title, the
    # claimed phase and the batch each do.
    seen = {revision}
    for change in (
        lambda d: d.poses["R1"].update(x=6.5),
        lambda d: d.fixed_copper.append({"ctype": "track"}),
        lambda d: setattr(d, "last_place", {"score": 2.0}),
        lambda d: setattr(d, "title", "Blinky 2"),
        lambda d: setattr(d, "phase", "placed"),
        lambda d: d.board["nets"][0].update(current=0.02),
    ):
        changed = load_design(store, "blinky")
        change(changed)
        assert changed.revision() not in seen
        seen.add(changed.revision())


def test_what_is_stale() -> None:
    design = _routed(_blinky())
    assert design.stale() == []

    moved = copy.deepcopy(design)
    moved.poses["R1"]["x"] = 6.5
    assert moved.stale() == ["routes.json", "checks/r1"]

    rerouted = copy.deepcopy(design)
    rerouted.routes["copper"] = []
    assert rerouted.stale() == ["checks/r1"]

    # Every scope names routes: a check with no routes stamp is stale when routes exist.
    unrouted = copy.deepcopy(design)
    unrouted.checks[0]["routes"] = None
    unrouted.routes["copper"] = []
    assert unrouted.stale() == ["checks/r1"]

    # A document that names no revision is stale: unknown is not current.
    unknown = copy.deepcopy(design)
    unknown.routes["for"] = None
    unknown.checks[0]["for"] = None
    assert unknown.stale() == ["routes.json", "checks/r1"]


def test_expect_refuses_the_second_of_two_writers(store: DocumentStore) -> None:
    revision = write_design(store, _blinky(), expect=None)
    with pytest.raises(RevisionConflict):
        write_design(store, _blinky(), expect=None)

    first, second = load_design(store, "blinky"), load_design(store, "blinky")
    first.poses["R1"]["x"] = 7.0
    second.poses["D1"]["x"] = 13.0
    moved = write_design(store, first, expect=revision)
    with pytest.raises(RevisionConflict) as refused:
        write_design(store, second, expect=revision)
    assert (refused.value.expected, refused.value.found) == (revision, moved)
    assert load_design(store, "blinky").poses["D1"]["x"] == 14.0
    assert write_design(store, second, expect=ANY) != moved


class _Recording(MemoryStore):
    """A store in memory that keeps the units it was given."""

    def __init__(self) -> None:
        super().__init__()
        self.units: list[list[Write | Delete]] = []

    def apply(self, changes: Any) -> dict[str, str | None]:
        self.units.append(list(changes))
        return super().apply(self.units[-1])


def test_a_design_is_written_as_one_unit_in_an_order_that_can_be_read() -> None:
    """The two documents of the revision first, the log and head last: on a store
    that is not atomic a process that dies in between leaves a design at
    its new revision whose derived documents read as stale, and no log
    line of a change that is not there."""
    store = _Recording()
    design = _routed(_blinky())
    design.script = "x = 1\n"
    design.notes = [{"name": "n", "kind": "question", "body": "?"}]
    design.log = [{"op": "route"}]
    design.order = {"jlc_order": {"batch": "B1"}}
    revision = write_design(store, design, expect=None)
    assert len(store.units) == 1
    assert [(type(c), c.name, c.expect) for c in store.units[0]] == [
        (Write, "blinky/board.json", None),
        (Write, "blinky/placement.json", None),
        (Write, "blinky/main.py", None),
        (Write, "blinky/routes.json", None),
        (Write, "blinky/checks/0001.json", None),
        (Write, "blinky/notes.jsonl", None),
        (Write, "blinky/order.json", None),
        (Write, "blinky/log.jsonl", None),
        (Write, "blinky/head.json", None),
    ]

    # What the design no longer has is removed in the same unit, after
    # what is written; each change expects the state the design was
    # written as.
    was = dict(design.stored or {})
    design.routes, design.checks, design.order = None, [], None
    design.log.append({"op": "rip"})
    write_design(store, design, expect=revision)
    assert len(store.units) == 2
    assert [(type(c), c.name, c.expect) for c in store.units[1]] == [
        (Write, "blinky/board.json", was["board.json"]),
        (Write, "blinky/placement.json", was["placement.json"]),
        (Write, "blinky/main.py", was["main.py"]),
        (Write, "blinky/notes.jsonl", was["notes.jsonl"]),
        (Delete, "blinky/checks/0001.json", was["checks/0001.json"]),
        (Delete, "blinky/order.json", was["order.json"]),
        (Delete, "blinky/routes.json", was["routes.json"]),
        (Write, "blinky/log.jsonl", was["log.jsonl"]),
        (Write, "blinky/head.json", was["head.json"]),
    ]
    # ANY overwrites content and still extends the head it found.
    previous = store.revision("blinky/head.json")
    design.log = []
    write_design(store, design, expect=ANY)
    assert {c.expect for c in store.units[2][:-1]} == {ANY}
    assert store.units[2][-1] == Write("blinky/head.json", design.head, expect=previous)
    assert (Delete, "blinky/log.jsonl") == (
        type(store.units[2][-2]),
        store.units[2][-2].name,
    )


def test_a_design_remembers_what_it_is_stored_as(store: DocumentStore) -> None:
    design = _routed(_blinky())
    assert design.stored is None
    write_design(store, design, expect=None)
    names = store.names("blinky/")
    assert names == [
        "blinky/board.json",
        "blinky/checks/0001.json",
        "blinky/head.json",
        "blinky/placement.json",
        "blinky/routes.json",
    ]
    stored = {name[len("blinky/") :]: store.revision(name) for name in names}
    assert design.stored == stored
    loaded = load_design(store, "blinky")
    assert loaded.stored == stored
    # It is not content: not compared, not shown, not of the revision.
    assert loaded == design and "stored" not in repr(loaded)
    loaded.stored = None
    assert loaded == design and loaded.revision() == design.revision()


def test_expect_holds_when_another_writer_gets_in_between() -> None:
    """The design is compared, and then another writer replaces board.json
    before the unit is made: the unit is refused, because the document is
    no longer the one that was compared, and nothing of it is written."""

    class Raced(MemoryStore):
        racing = False

        def apply(self, changes: Any) -> dict[str, str | None]:
            if self.racing:
                self.racing = False
                other = self.read_json("blinky/board.json")
                other["title"] = "the other writer's"
                self.write_json("blinky/board.json", other, expect=ANY)
            return super().apply(changes)

    store = Raced()
    revision = write_design(store, _blinky(), expect=ANY)
    for loaded in (True, False):
        mine = load_design(store, "blinky") if loaded else _blinky()
        mine.title = "Blinky"
        mine.poses["R1"]["x"] = 7.0
        store.write_json(
            "blinky/board.json",
            {**store.read_json("blinky/board.json"), "title": "Blinky"},
            expect=ANY,
        )
        placement = store.revision("blinky/placement.json")
        store.racing = True
        with pytest.raises(RevisionConflict, match=r"blinky/board\.json"):
            write_design(store, mine, expect=revision)
        assert store.read_json("blinky/board.json")["title"] == "the other writer's"
        assert store.revision("blinky/placement.json") == placement


def test_a_loaded_design_is_written_back_only_if_no_document_changed(
    store: DocumentStore,
) -> None:
    """The revision is of board.json and placement.json. Two writers that
    loaded the same design and changed only derived documents both expect
    the revision that is still there; the second would undo the first."""
    revision = write_design(store, _routed(_blinky()), expect=None)
    first, second = load_design(store, "blinky"), load_design(store, "blinky")

    first.checks.append({**first.checks[0], "run": "r2"})
    assert write_design(store, first, expect=revision) == revision
    second.routes["copper"] = []
    with pytest.raises(RevisionConflict) as added:
        write_design(store, second, expect=revision)
    assert added.value.name == "blinky/checks/0002.json"
    assert added.value.expected is None
    assert load_design(store, "blinky") == first

    # Changed, and removed.
    third = load_design(store, "blinky")
    first.routes["copper"] = [{"ctype": "track", "layer": "B.Cu", "net": "LED_A"}]
    write_design(store, first, expect=revision)
    third.notes = [{"name": "n", "kind": "question", "body": "?"}]
    with pytest.raises(RevisionConflict) as changed:
        write_design(store, third, expect=revision)
    assert changed.value.name == "blinky/routes.json"
    fourth = load_design(store, "blinky")
    first.checks = []
    write_design(store, first, expect=revision)
    with pytest.raises(RevisionConflict) as removed:
        write_design(store, fourth, expect=revision)
    assert removed.value.name == "blinky/checks/0001.json"
    assert removed.value.found is None
    assert load_design(store, "blinky") == first

    # The one who was refused loads again and is then the only writer.
    again = load_design(store, "blinky")
    again.notes = third.notes
    assert write_design(store, again, expect=revision) == revision
    # ANY overwrites, as it says.
    assert write_design(store, second, expect=ANY) == revision
    assert load_design(store, "blinky") == second


def test_a_design_from_another_store_expects_what_is_found() -> None:
    """A store's revisions are its own. A design loaded from one store and
    written to another that holds it at the same design revision is
    compared with what that store has."""

    class Versions(MemoryStore):
        """Revisions that are not the hashes of the two plain stores."""

        def revision(self, name: str) -> str | None:
            found = super().revision(name)
            return None if found is None else "v-" + found

        def read(self, name: str) -> Document:
            document = super().read(name)
            return Document(
                name, "v-" + document.revision, document.json, document.data
            )

        def apply(self, changes: Any) -> dict[str, str | None]:
            made = super().apply(changes)
            return {n: None if r is None else "v-" + r for n, r in made.items()}

    plain, other = MemoryStore(), Versions()
    revision = write_design(plain, _routed(_blinky()), expect=None)
    assert write_design(other, _routed(_blinky()), expect=None) == revision
    design = load_design(plain, "blinky")
    design.routes["copper"] = []
    assert write_design(other, design, expect=revision) == revision
    assert load_design(other, "blinky") == design
    # It is stored there now, so the next write expects that store's states.
    assert design.stored == load_design(other, "blinky").stored
    design.checks = []
    assert write_design(other, design, expect=revision) == revision
    with pytest.raises(RevisionConflict, match=r"blinky/board\.json"):
        write_design(plain, design, expect="0" * 64)


# --- the schema --------------------------------------------------------------------


def _board_document() -> dict[str, Any]:
    return _blinky().board_document()


@pytest.mark.parametrize(
    ("kind", "document", "says"),
    [
        ("board", {"form": 1, "title": "t"}, r"board: 'batch' is missing"),
        ("board", {"form": 2, "title": "t", "batch": {}}, r"board\.form: must be 1, is 2"),
        (
            "board",
            {"form": 1, "title": "t", "batch": {"components": [], "nets": [], "connections": [], "pads": []}},
            r"board\.batch: unknown key 'pads'",
        ),
        (
            "board",
            {"form": 1, "title": "t", "batch": {"components": [{"refdes": "R1", "x": 1.0}], "nets": [], "connections": []}},
            r"board\.batch\.components\[0\]: the key 'x' is not allowed here",
        ),
        (
            "placement",
            {"form": 1, "poses": {"R1": {"x": "left"}}, "fixed_copper": []},
            r"placement\.poses\.R1\.x: number expected, got string",
        ),
        (
            "placement",
            {"form": 1, "poses": {"R1": {"z": 1}}, "fixed_copper": []},
            r"placement\.poses\.R1: unknown key 'z'",
        ),
        (
            "routes",
            {"form": 1, "routes": {}, "copper": [], "planes": []},
            r"routes: 'for' is missing",
        ),
        (
            "routes",
            {"form": 1, "for": "abc", "routes": {}, "copper": [], "planes": []},
            r"routes\.for: 'abc' does not match",
        ),
        (
            "check",
            {"form": 1, "for": None, "routes": None, "run": "", "findings": [1]},
            r"check\.run: must not be empty; check\.findings\[0\]: object expected, got number",
        ),
        ("trace", [], r"trace: object expected"),
        ("trace", {}, r"trace: 'frames' is missing"),
        ("trace", {"frames": {}}, r"trace.frames: array expected"),
        ("trace", {"frames": [0]}, r"trace.frames\[0\]: object expected"),
        ("note", {"name": "n", "kind": "question"}, r"note: 'body' is missing"),
        ("change", {"at": None}, r"change: 'op' is missing"),
        ("footprints", {"footprints": {"C1": {}}}, r"footprints\.footprints\.C1: 'pads' is missing"),
        ("snapshot", {"form": 1, "content_hash": "h"}, r"snapshot: 'pins' is missing"),
    ],
)  # fmt: skip
def test_validate_says_where(kind: str, document: Any, says: str) -> None:
    with pytest.raises(DesignError, match=says):
        validate(document, kind)


def test_validate_passes_the_real_thing_and_names_at_most_five() -> None:
    validate(_board_document(), "board")
    validate(_blinky().placement_document(), "placement")
    many = {
        "form": 1,
        "poses": {f"R{i}": {"x": "?"} for i in range(8)},
        "fixed_copper": [],
    }
    with pytest.raises(DesignError, match=r"\(and 3 more\)$"):
        validate(many, "placement")


def test_the_loader_names_the_document(store: DocumentStore) -> None:
    write_design(store, _routed(_blinky()), expect=ANY)
    good = {
        name: store.revision(name)
        for name in store.names()
        if name != "blinky/head.json"
    }

    def broken(name: str, change: Any, says: str) -> None:
        if name.endswith(".json"):
            document = store.read_json(name)
            change(document)
            store.write_json(name, document, expect=ANY)
        else:
            store.write_bytes(name, change, expect=ANY)
        with pytest.raises(DesignError, match=says):
            load_design(store, "blinky")
        write_design(store, _routed(_blinky()), expect=ANY)
        assert {
            n: store.revision(n) for n in store.names() if n != "blinky/head.json"
        } == good

    broken(
        "blinky/board.json",
        lambda d: d["batch"]["components"][0].update(rot=90.0),
        r"blinky/board\.json\.batch\.components\[0\]: the key 'rot' is not allowed here",
    )
    broken(
        "blinky/placement.json",
        lambda d: d["poses"].update(U9={"x": 1.0}),
        r"placement\.json has a pose for \['U9'\], which board\.json does not have",
    )
    broken(
        "blinky/routes.json",
        lambda d: d.pop("copper"),
        r"blinky/routes\.json: 'copper' is missing",
    )
    broken(
        "blinky/checks/0001.json",
        lambda d: d.update(findings="none"),
        r"blinky/checks/0001\.json\.findings: array expected, got string",
    )
    broken(
        "blinky/notes.jsonl", b'{"name": "n"\n', r"blinky/notes\.jsonl:1 is not JSON"
    )
    broken(
        "blinky/log.jsonl",
        b'{"op": "put"}\n\n{"at": null}\n',
        r"blinky/log\.jsonl:3: 'op' is missing",
    )


_KEYWORDS = {
    "$ref", "type", "const", "enum", "not", "pattern", "minLength", "required",
    "properties", "additionalProperties", "propertyNames", "items", "description",
}  # fmt: skip


def test_the_schema_uses_only_what_the_validator_knows() -> None:
    """The validator is small on purpose. A keyword it does not know would
    be a rule that is written down and not enforced."""
    schema = design_files._schema()
    assert sorted(schema["$defs"]) == [
        "archive", "batch", "board", "change", "check", "component", "footprints", "head",
        "note", "order", "parts", "placement", "pose", "revision", "routes", "snapshot", "time", "trace",
    ]  # fmt: skip

    def walk(node: Any, where: str) -> None:
        assert isinstance(node, dict), where
        assert set(node) <= _KEYWORDS, (where, set(node) - _KEYWORDS)
        if "$ref" in node:
            assert node["$ref"].removeprefix("#/$defs/") in schema["$defs"], where
        for key in ("not", "items", "propertyNames"):
            if key in node:
                walk(node[key], f"{where}.{key}")
        if isinstance(node.get("additionalProperties"), dict):
            walk(node["additionalProperties"], f"{where}.additionalProperties")
        for name, member in node.get("properties", {}).items():
            walk(member, f"{where}.{name}")

    for name, entry in schema["$defs"].items():
        walk(entry, name)
    assert set(schema["$defs"]["batch"]["properties"]) == set(BATCH_KEYS)
    assert set(schema["$defs"]["pose"]["properties"]) == set(POSE_KEYS)
    assert schema["$defs"]["component"]["propertyNames"]["not"]["enum"] == list(
        POSE_KEYS
    )


# --- the two modules stand alone ---------------------------------------------------


def test_the_two_modules_load_nothing_of_precis() -> None:
    """In a fresh interpreter: the store, the form, a design written to a
    directory and read back, and no module of precis loaded by the end."""
    probe = (
        "import sys, tempfile\n"
        "from precis_pcb.design_files import design_from_batch, load_design, write_design\n"
        "from precis_pcb.docstore import DirectoryStore\n"
        "batch = {'components': [{'refdes': 'R1', 'x': 1.0, 'y': 2.0}], 'nets': [], 'connections': []}\n"
        "with tempfile.TemporaryDirectory() as root:\n"
        "    store = DirectoryStore(root)\n"
        "    write_design(store, design_from_batch('d', 'D', batch), expect=None)\n"
        "    assert load_design(store, 'd').batch() == batch\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('precis', 'precis_web', 'psycopg')))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "[]"


# --- the two commands ----------------------------------------------------------------


def test_from_script_and_show(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "designs"
    assert (
        design_files.main(
            ["from-script", str(BLINKY), "--root", str(root), "--slug", "blinky"]
        )
        == 0
    )
    made = capsys.readouterr().out
    assert "blinky: blinky\n" in made
    assert "components  2 (2 with a pose)" in made
    assert sorted(p.name for p in (root / "blinky").iterdir()) == [
        "board.json", "head.json", "main.py", "placement.json",
    ]  # fmt: skip
    assert (root / "blinky/main.py").read_bytes() == BLINKY.read_bytes()

    assert design_files.main(["show", "--root", str(root)]) == 0
    assert capsys.readouterr().out == "blinky\n"
    assert design_files.main(["show", "blinky", "--root", str(root)]) == 0
    assert capsys.readouterr().out == made

    assert design_files.main(["show", "nope", "--root", str(root)]) == 1
    assert "error: no design 'nope'" in capsys.readouterr().err
    (root / "blinky/placement.json").write_text(
        '{"form": 1, "poses": 3}', encoding="utf-8"
    )
    assert design_files.main(["show", "blinky", "--root", str(root)]) == 1
    assert "blinky/placement.json: 'fixed_copper' is missing" in capsys.readouterr().err
    assert design_files.main(["show", "--root", str(tmp_path / "absent")]) == 1
    assert "error: no directory" in capsys.readouterr().err


# --- the worked design ---------------------------------------------------------------


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def test_the_worked_design_is_in_the_form() -> None:
    store = DirectoryStore(DESIGNS)
    assert list_designs(store) == ["blinky"]
    design = load_design(store, "blinky")
    assert design.stale() == []
    assert design.batch() == _batch(BLINKY)
    assert design.script == BLINKY.read_text(encoding="utf-8")
    assert len(design.routes["copper"]) == 1
    assert [c["run"] for c in design.checks] == ["0001"]
    assert [n["kind"] for n in design.notes] == ["question", "answer"]
    assert [line["op"] for line in design.log] == ["from-script", "route", "check"]
    assert {line["after"] for line in design.log} == {design.revision()}
    # Every JSON document is spelled the way the directory store spells it:
    # loading and writing the design changes no byte.
    copy_root = DESIGNS.parent / "designs"
    before = _files(copy_root / "blinky")
    assert sorted(before) == [
        "board.json", "checks/0001.json", "head.json", "log.jsonl", "main.py", "notes.jsonl",
        "placement.json", "routes.json",
    ]  # fmt: skip
    for name, data in before.items():
        if name.endswith(".json"):
            assert data.decode("utf-8") == _spelled(json.loads(data)), name


def _spelled(value: Any) -> str:
    from precis_pcb.docstore import readable_json

    return readable_json(value)


def test_the_worked_design_is_what_its_generator_makes(tmp_path: Path) -> None:
    """``examples/designs/make.py`` routes and checks the board offline and
    writes the design; the committed files are its output, byte for byte."""
    generator = load_module(DESIGNS / "make.py", "make_blinky")
    revision = generator.make(tmp_path)
    assert revision == load_design(DirectoryStore(DESIGNS), "blinky").revision()
    assert _files(tmp_path / "blinky") == _files(DESIGNS / "blinky")


def test_catalogue_facts_are_optional_and_not_of_the_revision() -> None:
    design = _blinky()
    revision = design.revision()
    design.parts = {
        "parts": {"C123": {"description": None, "params": {}, "basic": True}},
        "missing": ["C456"],
    }
    documents = MemoryStore()
    write_design(documents, design, expect=None)
    back = load_design(documents, design.slug)
    assert back.parts == design.parts
    assert back.revision() == revision
    back.parts = None
    write_design(documents, back, expect=revision)
    assert documents.revision("blinky/parts.json") is None


def test_stored_generator_output_is_of_the_revision_but_not_the_batch() -> None:
    design = _blinky()
    revision, batch = design.revision(), design.batch()
    design.generated = {
        "g": {
            "version": 1,
            "refdes": "G1",
            "ledger": {},
            "features": [],
            "measures": [],
        }
    }
    assert design.revision() != revision
    assert design.batch() == batch
    assert round_trip(design).generated == design.generated


def test_all_scopes_stale_when_routes_appear_or_disappear() -> None:
    for scope in ("netlist", "placed", "full"):
        design = _blinky()
        design.checks = [
            {
                "for": design.revision(),
                "routes": None,
                "run": "before",
                "scope": scope,
                "findings": [],
            }
        ]
        assert design.stale() == []
        design.routes = {
            "for": design.revision(),
            "routes": {},
            "copper": [],
            "planes": [],
        }
        assert design.stale() == ["checks/before"]
        design.checks[0]["routes"] = content_hash(design.routes_document())
        assert design.stale() == []
        design.routes = None
        assert design.stale() == ["checks/before"]
