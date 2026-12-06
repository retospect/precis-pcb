"""The document namespace and its host services, exercised without a database."""

from pathlib import Path
from types import SimpleNamespace

import mcp_dispatch_store as docstore
import pytest
from mcp_dispatch_store import (
    ANY,
    Delete,
    DirectoryStore,
    MemoryStore,
    RevisionConflict,
    Write,
)
from mcp_dispatch_store.testing import check_store

from precis_pcb.design_files import load_design, write_design
from precis_pcb.host import (
    NAMESPACE,
    Answer,
    Catalog,
    Described,
    Designs,
    Found,
    Host,
    Jobs,
    Models,
    Namespace,
    Queued,
    Things,
)
from tests.host_memory import MemoryHost


def test_document_contract():
    check_store(lambda: MemoryHost().documents(), docstore)


def test_design_lifetime():
    host = MemoryHost(by="author")
    documents = host.documents()
    examples = Path(__file__).resolve().parents[1] / "examples" / "designs"
    blinky = load_design(DirectoryStore(examples), "blinky")
    assert documents.thing("blinky") is None
    assert documents.slug_of(1) is None
    assert not host.retired(1)
    write_design(documents, blinky, expect=None)
    number = documents.thing("blinky")
    assert number == 1
    assert documents.slug_of(number) == "blinky"
    assert host.described(number) == Described(
        blinky.title,
        f"{blinky.title} (PCB design). 2 parts: LED, R1. Nets: LED_A, VIN.",
        {"parts": 2, "nets": 2},
    )

    design = load_design(host.documents(tx=object()), "blinky")
    before = design.revision()
    design.title = "Signal test"
    design.phase = "placed"
    write_design(documents, design, expect=before)
    current = host.described(number)
    assert documents.thing("blinky") == number
    assert current == Described(
        "Signal test",
        "Signal test (PCB design). 2 parts: LED, R1. Nets: LED_A, VIN.",
        {"parts": 2, "nets": 2, "phase": "placed"},
    )
    board = "blinky/design.json"
    revision = documents.read(board).revision
    assert documents.versions(board)[0].by == "author"
    documents.delete(board, expect=revision)
    assert host.retired(number)
    assert host.described(number) is None
    assert documents.thing("blinky") == number and documents.slug_of(number) == "blinky"
    # The identity of a design of this kind is None: a board written again
    # under the slug is a new thing, and the retired one stays retired.
    documents.restore(board, revision, expect=None)
    new = documents.thing("blinky")
    assert new != number and host.retired(number) and not host.retired(new)
    assert documents.slug_of(number) is None and documents.slug_of(new) == "blinky"
    assert host.described(new) == current


def test_names_and_absent_board():
    docs = MemoryHost().documents()
    docs.write_json("archived/board.json", {"title": "Legacy"}, expect=None)
    assert docs.thing("archived") is None
    assert NAMESPACE.name == "pcb"
    for local in (
        "design.json",
        "checks/0001.json",
        "snapshots/0012.json",
        "order.json",
        "log.jsonl",
        "notes.jsonl",
        "archive/ref.json",
        "archive/rows/pcb_boards.json",
        "runs/123/summary.txt",
        "runs/123/run.json",
        "runs/abc/files/pins.json",
        "out/fab.zip",
    ):
        assert NAMESPACE.design_of(f"sensor-2/{local}") == "sensor-2"
    for name in (
        "design.json",
        "sensor-2",
        "sensor-2/",
        "sensor-2/runs//pins.json",
        "../design.json",
    ):
        assert NAMESPACE.design_of(name) is None
    assert NAMESPACE.describe("sensor-2", lambda name: None) is None


def test_the_old_layout_describes_no_live_design():
    # A store that skipped `precis pcb convert-designs` holds the seven old
    # documents of a design and no design.json: the host sees no live
    # design there, not a half-read one.
    store = MemoryStore()
    for name in ("board", "placement", "routes", "footprints", "parts"):
        store.write_json(f"sensor-2/{name}.json", {"form": 1}, expect=None)
    store.write_json("sensor-2/head.json", {"form": 1, "n": 1}, expect=None)

    def read(name):
        return store.read(name) if store.revision(name) is not None else None

    assert NAMESPACE.describe("sensor-2", read) is None


class _TestNamespace:
    name = "test"
    design_of = staticmethod(NAMESPACE.design_of)

    def describe(self, slug, read):
        board = read(f"{slug}/design.json")
        return Described(data={}, **board.json) if board else None


@pytest.mark.parametrize("retire_first", [False, True])
def test_thing_keeps_its_identity(retire_first):
    host = MemoryHost(_TestNamespace())
    docs = host.documents()
    board = "test/design.json"
    original = {"title": "Original", "text": "", "identity": "original"}
    docs.write_json(board, original, expect=None)
    old = docs.thing("test")
    assert old == 1

    # Described with None while live: the same design.
    docs.write_json(board, {**original, "identity": None}, expect=ANY)
    assert docs.thing("test") == old
    docs.delete(board, expect=ANY)
    assert docs.thing("test") == old and docs.slug_of(old) == "test"
    # Described with the identity kept on the retired thing: revived.
    docs.write_json(board, original, expect=None)
    assert docs.thing("test") == old
    assert not host.retired(old)

    if retire_first:
        docs.delete(board, expect=ANY)
    docs.write_json(board, {**original, "identity": "replacement"}, expect=ANY)
    new = docs.thing("test")
    assert new == 2 and not host.retired(new)
    assert host.retired(old) and host.described(old) is None
    assert docs.slug_of(old) is None and docs.slug_of(new) == "test"


def test_identity_none_is_never_revived_by_a_put():
    host = MemoryHost(_TestNamespace())
    docs = host.documents()
    board = "test/design.json"
    plain = {"title": "Original", "text": "", "identity": None}
    docs.write_json(board, plain, expect=None)
    old = docs.thing("test")
    docs.write_json(board, {**plain, "title": "Changed"}, expect=ANY)
    assert docs.thing("test") == old

    docs.delete(board, expect=ANY)
    assert host.retired(old) and docs.thing("test") == old
    docs.write_json(board, plain, expect=None)
    new = docs.thing("test")
    assert new is not None and new != old and not host.retired(new)
    assert host.retired(old) and host.described(old) is None
    assert docs.slug_of(old) is None and docs.slug_of(new) == "test"


def test_search():
    docs = MemoryHost(_TestNamespace()).documents()
    for slug, title, text in (
        ("z", "Signal", "clock"),
        ("b", "Clock", ""),
        ("a", "LED", "SIGNAL"),
        ("c", "Power", ""),
        ("retired", "Signal clock", ""),
    ):
        docs.write_json(
            f"{slug}/design.json", {"title": title, "text": text}, expect=None
        )
    docs.delete("retired/design.json", expect=ANY)
    query = "  sIgNaL\tCLOCK "
    hits = docs.search(query, limit=10)
    assert all(isinstance(hit, Found) for hit in hits)
    assert [(hit.slug, hit.title, hit.score) for hit in hits] == [
        ("z", "Signal", 1.0),
        ("a", "LED", 0.5),
        ("b", "Clock", 0.5),
    ]
    assert [hit.slug for hit in docs.search(query, limit=2)] == ["z", "a"]
    assert docs.search(query, limit=0) == []
    assert docs.search("  ", limit=3) == []
    assert docs.search("unmatched", limit=3) == []


def test_search_card_orders_distinct_labels_and_limits_nets():
    host = MemoryHost()
    host.documents().write_json(
        "demo/design.json",
        {
            "board": {
                "title": "Demo",
                "batch": {
                    "components": [
                        {"refdes": "U1", "label": "amp"},
                        {"refdes": "U2", "label": "amp"},
                    ],
                    "nets": [{"name": str(i)} for i in reversed(range(10))],
                },
            },
        },
        expect=None,
    )
    assert host.described(1) == Described(
        "Demo",
        "Demo (PCB design). 2 parts: amp. Nets: 0, 1, 2, 3, 4, 5, 6, 7.",
        {"parts": 2, "nets": 10},
    )


def test_callbacks_observe_only_committed_changes():
    names = []
    descriptions = []

    class RecordingNamespace:
        name = "test"

        def design_of(self, name):
            names.append(name)
            return NAMESPACE.design_of(name)

        def describe(self, slug, read):
            descriptions.append(slug)
            board = read(f"{slug}/design.json")
            if board is None:
                return None
            note = read(f"{slug}/notes.jsonl")
            return Described(board.json, note.data.decode() if note else "", {})

    host = MemoryHost(RecordingNamespace())
    docs = host.documents()
    docs.apply(
        iter(
            [
                Write("a/design.json", "A", expect=None),
                Write("b/design.json", "B", expect=None),
                Write("a/notes.jsonl", b"first", expect=None),
                Write("shared.txt", b"none", expect=None),
            ]
        )
    )
    assert names == ["a/design.json", "b/design.json", "a/notes.jsonl", "shared.txt"]
    assert descriptions == ["a", "b"]
    assert host.described(1) == Described("A", "first", {})
    assert host.described(2) == Described("B", "", {})
    names.clear()
    descriptions.clear()
    with pytest.raises(RevisionConflict):
        docs.apply(
            [
                Delete("b/design.json", expect=ANY),
                Write("a/design.json", "wrong", expect=None),
            ]
        )
    assert not names and not descriptions
    assert host.described(1) == Described("A", "first", {})
    assert host.described(2) == Described("B", "", {})
    docs.write_bytes("a/notes.jsonl", b"second", expect=ANY)
    docs.write_json("b/design.json", "new", expect=ANY)
    assert descriptions == ["a", "b"]
    assert host.described(1) == Described("A", "second", {})
    assert host.described(2) == Described("new", "", {})
    docs.write_json("unused/parts.json", {}, expect=None)
    assert docs.thing("unused") is None


def test_catalogue():
    catalog = MemoryHost().catalog
    assert catalog.part("C42") is None and catalog.footprint("C42") is None
    catalog.parts["C42"] = {"basic": True}
    catalog.put_footprint("C42", {"pads": []})
    assert catalog.part("C42") == {"basic": True}
    assert catalog.footprint("C42") == {"pads": []}
    catalog.refreshes.update(C42="hit", C43="error: unavailable")
    assert [catalog.refresh(n) for n in ("C42", "C43", "C44")] == [
        "hit",
        "error: unavailable",
        "miss",
    ]


def test_catalogue_reads():
    catalog = MemoryHost().catalog
    catalog.parts.update(
        C42={"mfr_part": "AbC", "mfr": "A", "package": "0603", "params": {"ohms": 10}},
        C43={"mfr_part": "abc", "mfr": "B", "package": "0402"},
        C44={"mfr_part": "XYZ", "mfr": "B", "package": "0603", "params": {"ohms": 20}},
    )
    catalog.records["C42"] = 7
    assert sorted(catalog.with_mpn("ABC")) == [("C42", "A"), ("C43", "B")]
    assert catalog.with_mpn("AB") == []
    assert dict(catalog.in_package("0603")) == {
        "C42": {"ohms": 10},
        "C44": {"ohms": 20},
    }
    assert catalog.in_package("0805") == []
    assert catalog.record("C42") == 7
    assert catalog.record("C43") is None
    assert catalog.records == {"C42": 7}


def test_jobs():
    jobs = MemoryHost().jobs
    request = dict(
        job_type="pcb_review",
        executor="job_inproc",
        parent_id=2,
        params={"item": "env"},
        idem_key="review:2",
    )
    first = jobs.queue(**request)
    assert isinstance(first, Queued) and first.body
    reused = jobs.queue(**{**request, "parent_id": 3})
    assert reused.reused is True and first.reused is False
    assert reused.ref_id == first.ref_id == 1
    assert reused.body == first.body
    other = {**request, "idem_key": "review:3"}
    second = jobs.queue(**other)
    assert second.ref_id == 2 and second.reused is False
    assert jobs.queued == [request, other]


def test_models():
    models = MemoryHost().models
    good = SimpleNamespace(text="yes", data={"ok": True}, error=None)
    failed = SimpleNamespace(text="", data=None, error="unavailable")
    models.answers.extend([good, failed])
    request = dict(
        tier="medium", source="pcb-review", prompt="Review", ref_id=4, timeout_s=120
    )
    assert models.ask(**request) is good
    assert isinstance(good, Answer)
    assert models.ask(tier="big", source="design-chat", prompt="Move") is failed
    assert models.requests == [
        request,
        dict(tier="big", source="design-chat", prompt="Move", ref_id=None),
    ]


def test_protocols():
    host = MemoryHost()
    assert isinstance(NAMESPACE, Namespace)
    assert isinstance(host, Host)
    assert isinstance(host.documents(), Things)
    assert isinstance(host.documents(), Designs)
    assert isinstance(host.catalog, Catalog)
    assert isinstance(host.jobs, Jobs)
    assert isinstance(host.models, Models)
