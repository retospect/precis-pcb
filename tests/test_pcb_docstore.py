"""The document store: one contract, held by both implementations.

The contract is ``tests/docstore_contract.py``: one function over a store
factory, with nothing of this package in it, so that a store built
elsewhere is held to the same text. Here it runs against
:class:`MemoryStore` and :class:`DirectoryStore`, one case per rule. Tests
for their clocks, file layout and JSON spellings follow.
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from precis_pcb import docstore
from precis_pcb.docstore import (
    ANY,
    BadDocument,
    BadName,
    Delete,
    DirectoryStore,
    DocumentStore,
    MemoryStore,
    Restore,
    RevisionConflict,
    Version,
    Write,
    canonical_json,
    check_name,
    readable_json,
    revision_of,
)

pytest.register_assert_rewrite("tests.docstore_contract")
from tests import docstore_contract as contract

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(params=["memory", "directory"])
def make(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[], DocumentStore]:
    """A factory of fresh, empty stores of one kind."""

    def fresh() -> DocumentStore:
        if request.param == "memory":
            return MemoryStore()
        return DirectoryStore(tempfile.mkdtemp(dir=tmp_path))

    return fresh


@pytest.fixture
def store(make: Callable[[], DocumentStore]) -> DocumentStore:
    return make()


# --- the contract --------------------------------------------------------------


@pytest.mark.parametrize("check", contract.CHECKS, ids=lambda check: check.__name__)
def test_the_contract(check: Callable[[Any, Any], None], store: DocumentStore) -> None:
    check(store, docstore)


def test_check_store_holds_a_store_to_every_rule(
    make: Callable[[], DocumentStore],
) -> None:
    contract.check_store(make, docstore)


def test_check_store_names_the_rule_a_store_breaks() -> None:
    class Silent(MemoryStore):
        atomic = "yes"  # type: ignore[assignment]

    class Overwriting(MemoryStore):
        """Takes a revision for a wish: it writes over whatever is there."""

        def apply(self, changes: Any) -> dict[str, str | None]:
            return super().apply(
                [
                    Write(c.name, c.content, expect=ANY)
                    if isinstance(c, Write) and isinstance(c.expect, str)
                    else c
                    for c in changes
                ]
            )

    class HoldsBoth(MemoryStore):
        """What a dict can: `a` beside `a/b.json`."""

        def _clear(self, steps: Any) -> None:
            return None

    with pytest.raises(AssertionError, match="^a_store_says_whether_a_unit_is_atomic"):
        contract.check_store(Silent, docstore)
    with pytest.raises(AssertionError, match="^expect_is_compare_and_swap: "):
        contract.check_store(Overwriting, docstore)
    with pytest.raises(AssertionError, match="^a_name_is_not_a_directory_of_another: "):
        contract.check_store(HoldsBoth, docstore)


def test_the_contract_imports_the_standard_library_only() -> None:
    """It is copied as it is to where another store is built."""
    assert _imports(Path(contract.__file__)) <= set(sys.stdlib_module_names)


# --- what is of these two stores -----------------------------------------------


def test_both_are_document_stores(store: DocumentStore) -> None:
    assert isinstance(store, DocumentStore)


def test_a_unit_is_atomic_in_memory_and_not_on_a_directory(tmp_path: Path) -> None:
    assert MemoryStore().atomic is True
    assert DirectoryStore(tmp_path).atomic is False


def test_the_revision_is_a_hash_of_the_content(store: DocumentStore) -> None:
    """Of the value for JSON, so its spelling does not count, and the same
    in both stores, so a design moved from one to the other keeps its
    documents' revisions."""
    value = {"b": [1, 2.5, None, True], "a": {"é": "x", "n": -0.0}}
    assert store.write_json("d/board.json", value, expect=None) == revision_of(value)
    first = store.write_json("a.json", {"x": 1, "y": [1, 2]}, expect=None)
    second = store.write_json("b.json", {"y": (1, 2), "x": 1}, expect=None)
    assert first == second == store.read("b.json").revision
    data = b"\x00\xff line\n"
    assert store.write_bytes("d/out/gerbers.zip", data, expect=None) == revision_of(
        data
    )
    made = store.apply([Write("c.json", value, expect=None)])
    assert made == {"c.json": revision_of(value)}


def test_a_change_is_a_write_or_a_delete_and_names_its_expectation() -> None:
    write = Write("a.json", {"n": 1}, expect=None)
    assert (write.name, write.content, write.expect) == ("a.json", {"n": 1}, None)
    assert Delete("a.json", expect=ANY) == Delete("a.json", expect=ANY)
    assert repr(ANY) == "ANY"
    with pytest.raises(TypeError):
        Write("a.json", {}, None)  # type: ignore[misc]


def test_a_bad_name_says_the_rule() -> None:
    with pytest.raises(BadName, match="lower-case letter or a digit"):
        check_name("d/Board.json")
    assert check_name("d/board.json") == "d/board.json"


def test_a_name_that_would_be_a_directory_names_both_documents(
    store: DocumentStore,
) -> None:
    store.write_json("nano/checks/0001.json", {}, expect=None)
    store.write_bytes("nano/main.py", b"", expect=None)
    with pytest.raises(BadName, match=r"'nano/main\.py' would be a directory of"):
        store.write_json("nano/main.py/x.json", {}, expect=None)
    with pytest.raises(BadName, match="is not a directory of another's"):
        store.write_bytes("nano/checks", b"", expect=None)
    with pytest.raises(BadName, match="'n' would be a directory of 'n/m.json'"):
        store.apply([Write("n/m.json", 1, expect=None), Write("n", b"", expect=None)])
    assert store.names() == ["nano/checks/0001.json", "nano/main.py"]


# --- the two spellings of JSON ------------------------------------------------


def test_canonical_json_is_the_form_of_the_board_script_api() -> None:
    from precis_geom.pcb import canonical_json as of_the_api

    value = {"z": [1.0, 2, "é", None], "a": {"b": False, "a": 1e-7}}
    assert (
        canonical_json(value)
        == of_the_api(value)
        == ('{"a":{"a":1e-07,"b":false},"z":[1.0,2,"é",null]}')
    )


def test_readable_json_is_stable_and_reads_back() -> None:
    value = {
        "form": 1,
        "empty": {},
        "note": "é",
        "pads": [
            {"h": 1.0, "pin": "1", "shape": "rect", "w": 0.9, "x": -0.8, "y": 0.0},
            {"h": 1.0, "pin": "2", "shape": "rect", "w": 0.9, "x": 0.8, "y": 0.0},
        ],
        "path": [[0, 0], [20.0, 0], [20.0, 15.0], [0, 15.0], [0, 0]],
    }
    text = readable_json(value)
    assert json.loads(text) == value
    assert text == readable_json(json.loads(text))
    assert text == (
        "{\n"
        ' "empty": {},\n'
        ' "form": 1,\n'
        ' "note": "é",\n'
        ' "pads": [\n'
        '  {"h": 1.0, "pin": "1", "shape": "rect", "w": 0.9, "x": -0.8, "y": 0.0},\n'
        '  {"h": 1.0, "pin": "2", "shape": "rect", "w": 0.9, "x": 0.8, "y": 0.0}\n'
        " ],\n"
        ' "path": [[0, 0], [20.0, 0], [20.0, 15.0], [0, 15.0], [0, 0]]\n'
        "}\n"
    )


def test_readable_json_keeps_on_one_line_what_fits_in_a_hundred_characters() -> None:
    fits, too_long = ["a" * 96], ["a" * 97]
    assert readable_json(fits) == '["' + "a" * 96 + '"]\n'
    assert readable_json(too_long) == '[\n "' + "a" * 97 + '"\n]\n'
    # Indentation counts: the same list one level down has one character less.
    assert readable_json({"k": fits, "pad": "x" * 100}).splitlines()[1:4] == [
        ' "k": [',
        '  "' + "a" * 96 + '"',
        " ],",
    ]


# --- what only memory keeps ------------------------------------------------


def test_memory_uses_the_current_utc_time_by_default() -> None:
    store = MemoryStore()
    before = datetime.now(UTC)
    revision = store.write_bytes("a", b"x", expect=None)
    after = datetime.now(UTC)
    [version] = store.versions("a")
    assert version.revision == revision and version.by is None
    assert version.at is not None and version.at.utcoffset() == timedelta(0)
    assert before <= version.at <= after


def test_memory_dates_and_attributes_each_change_of_a_unit_together() -> None:
    start = datetime(2026, 12, 6, 9, tzinfo=timezone(timedelta(hours=2)))
    times = iter(start + timedelta(hours=i) for i in range(3))
    store = MemoryStore(by="editor", clock=lambda: next(times))
    assert store.history is True
    a = store.write_json("a.json", None, expect=None)
    made = store.apply(
        [Write("a.json", False, expect=a), Write("b", b"x", expect=None)]
    )
    store.apply(
        [Restore("a.json", a, expect=made["a.json"]), Delete("b", expect=made["b"])]
    )
    first = start.astimezone(UTC)
    second, third = first + timedelta(hours=1), first + timedelta(hours=2)
    assert store.versions("a.json") == [
        Version(a, third, "editor"),
        Version(made["a.json"], second, "editor"),
        Version(a, first, "editor"),
    ]
    assert store.versions("b") == [
        Version(None, third, "editor"),
        Version(made["b"], second, "editor"),
    ]
    assert all(
        v.at is not None and v.at.utcoffset() == timedelta(0)
        for v in store.versions("a.json")
    )


def test_memory_keeps_times_in_order_when_the_clock_steps_back() -> None:
    first = datetime(2026, 12, 6, tzinfo=UTC)
    times = iter([first, first - timedelta(seconds=1)])
    store = MemoryStore(clock=lambda: next(times))
    a = store.write_bytes("a", b"one", expect=None)
    made = store.apply([Write("a", b"two", expect=a), Write("b", b"x", expect=None)])
    assert store.versions("a") == [
        Version(made["a"], first, None),
        Version(a, first, None),
    ]
    assert store.versions("b") == [Version(made["b"], first, None)]


# --- what only a directory shows -------------------------------------------


def test_directory_dates_its_current_revision_from_the_file(tmp_path: Path) -> None:
    store = DirectoryStore(tmp_path)
    assert store.history is False
    path = tmp_path / "board.json"
    revision = store.write_json(path.name, {"a": 1}, expect=None)
    # A hand-edited spelling and time make an accidental rewrite observable.
    path.write_bytes(b'{ "a" : 1 }')
    os.utime(path, (1234567890, 1234567890))
    expected = [Version(revision, datetime.fromtimestamp(1234567890, UTC), None)]
    assert store.versions(path.name) == expected
    assert store.restore(path.name, revision, expect=revision) == revision
    assert store.apply([Restore(path.name, revision, expect=ANY)]) == {
        path.name: revision
    }
    assert store.versions(path.name) == expected
    assert path.read_bytes() == b'{ "a" : 1 }'


def test_directory_layout_and_what_it_ignores(tmp_path: Path) -> None:
    root = tmp_path / "designs"
    with pytest.raises(FileNotFoundError):
        DirectoryStore(root)
    store = DirectoryStore(root, create=True)
    store.write_json("nano/board.json", {"b": 1, "a": [1, 2]}, expect=None)
    store.write_bytes("nano/main.py", b"x = 1\n", expect=None)
    assert (root / "nano/board.json").read_text(encoding="utf-8") == (
        '{"a": [1, 2], "b": 1}\n'
    )
    assert (root / "nano/main.py").read_bytes() == b"x = 1\n"
    # A lock file, a version-control directory and a leftover temporary file
    # are not documents.
    (root / ".git").mkdir()
    (root / ".git/config.json").write_text("{}")
    (root / "nano/.tmp-leftover").write_text("x")
    (root / "nano/.DS_Store").write_text("x")
    assert store.names() == ["nano/board.json", "nano/main.py"]
    # Deleting the last document of a directory removes the directory.
    store.write_json("nano/checks/0001.json", {}, expect=None)
    store.delete("nano/checks/0001.json", expect=ANY)
    assert not (root / "nano/checks").exists()
    assert (root / "nano").is_dir()


def test_directory_reads_a_file_a_person_edited(tmp_path: Path) -> None:
    store = DirectoryStore(tmp_path, create=True)
    before = store.write_json("d/board.json", {"title": "a", "n": [1, 2]}, expect=None)
    path = tmp_path / "d/board.json"
    # Respelled, same value: the same revision.
    path.write_text('{ "n": [1,\n 2], "title": "a" }', encoding="utf-8")
    assert store.revision("d/board.json") == before
    assert store.read("d/board.json").revision == before
    # Changed: another revision, and a write that expected the old one fails.
    path.write_text('{"n": [1, 2], "title": "b"}', encoding="utf-8")
    assert store.revision("d/board.json") != before
    with pytest.raises(RevisionConflict):
        store.write_json("d/board.json", {}, expect=before)
    assert store.read_json("d/board.json")["title"] == "b"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(BadDocument, match=r"d/board\.json"):
        store.read_json("d/board.json")


def test_directory_does_not_follow_a_name_out_of_the_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text("{}")
    root = tmp_path / "root"
    root.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    store = DirectoryStore(root)
    with pytest.raises(BadName):
        store.read_json("link/secret.json")
    with pytest.raises(BadName):
        store.write_json("link/new.json", {}, expect=ANY)
    assert store.names() == []
    assert not (outside / "new.json").exists()


def test_directory_makes_a_unit_in_the_order_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not atomic: when the process dies in the middle, the files replaced
    up to then stay. The caller orders a unit so that this can be read."""
    store = DirectoryStore(tmp_path)
    store.write_json("d/a.json", 1, expect=None)
    real = DirectoryStore._replace
    written: list[str] = []

    def dies_at_the_second(path: Path, data: bytes) -> None:
        if len(written) == 1:
            raise OSError("the disk is full")
        written.append(path.name)
        real(path, data)

    monkeypatch.setattr(DirectoryStore, "_replace", staticmethod(dies_at_the_second))
    with pytest.raises(OSError, match="the disk is full"):
        store.apply(
            [
                Write("d/b.json", 2, expect=None),
                Write("d/a.json", 3, expect=ANY),
                Write("d/c.json", 4, expect=None),
            ]
        )
    assert written == ["b.json"]
    assert store.names() == ["d/a.json", "d/b.json"]
    assert (store.read_json("d/a.json"), store.read_json("d/b.json")) == (1, 2)


def test_directory_refuses_a_name_before_it_changes_a_file(tmp_path: Path) -> None:
    """The operating system refuses a file where a directory is, and a
    file under a file, with errors of its own and only when the write's
    turn comes. The store says it first, so a unit is not made in part."""
    store = DirectoryStore(tmp_path)
    store.write_bytes("d/main.py", b"", expect=None)
    store.write_json("d/checks/0001.json", {}, expect=None)
    for clash in (
        Write("d/checks", b"", expect=None),
        Write("d/main.py/x.json", {}, expect=None),
    ):
        with pytest.raises(BadName):
            store.apply([Write("d/first.json", 1, expect=None), clash])
        assert not (tmp_path / "d/first.json").exists()
    assert sorted(p.name for p in (tmp_path / "d").iterdir()) == ["checks", "main.py"]
    # A directory that holds no document is in the way all the same: one a
    # person made, one with a file that is no document, a file that no
    # legal name leads to.
    (tmp_path / "d/empty").mkdir()
    (tmp_path / "d/kept").mkdir()
    (tmp_path / "d/kept/README.md").write_text("a person's own\n")
    (tmp_path / "d/dangling").symlink_to(tmp_path / "nowhere")
    for name in ("d/empty", "d/kept", "d/dangling/x.txt"):
        with pytest.raises(BadName):
            store.write_bytes(name, b"", expect=ANY)
    # (the link that leads to no file is not listed: it cannot be read)
    assert store.names() == ["d/checks/0001.json", "d/main.py"]
    assert store.revision("d/dangling") is None
    assert (tmp_path / "d/kept/README.md").read_text() == "a person's own\n"
    # Under a directory that holds no document yet a document is written.
    store.write_json("d/empty/a.json", 1, expect=None)
    assert store.read_json("d/empty/a.json") == 1


def test_directory_does_not_list_a_file_that_has_no_legal_name(tmp_path: Path) -> None:
    store = DirectoryStore(tmp_path)
    store.write_json("nano/board.json", {}, expect=None)
    (tmp_path / "nano/README.md").write_text("a person's own\n")
    (tmp_path / "nano/_scratch.json").write_text("{}")
    (tmp_path / "Notes").mkdir()
    (tmp_path / "Notes/a.json").write_text("{}")
    assert store.names() == ["nano/board.json"]
    with pytest.raises(BadName):
        store.read("nano/README.md")
    # What is not a document is left where it is.
    store.delete("nano/board.json", expect=ANY)
    assert (tmp_path / "nano/README.md").read_text() == "a person's own\n"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    return imported


def test_the_store_module_imports_nothing_of_precis() -> None:
    """The store is the bottom of the kernel half: standard library only."""
    imported = _imports(Path(docstore.__file__))
    assert imported <= set(sys.stdlib_module_names), imported - set(
        sys.stdlib_module_names
    )
