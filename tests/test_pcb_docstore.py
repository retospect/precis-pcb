"""The document store: one contract, held by both implementations.

Every test of the contract runs against :class:`MemoryStore` and
:class:`DirectoryStore`. What only a directory can show (the files it
leaves, what it ignores) is at the end.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

from precis_pcb import docstore
from precis_pcb.docstore import (
    ANY,
    BadDocument,
    BadName,
    DirectoryStore,
    DocumentMissing,
    DocumentStore,
    MemoryStore,
    RevisionConflict,
    canonical_json,
    check_name,
    readable_json,
    revision_of,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(params=["memory", "directory"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> DocumentStore:
    if request.param == "memory":
        return MemoryStore()
    return DirectoryStore(tmp_path / "root", create=True)


def test_both_are_document_stores(store: DocumentStore) -> None:
    assert isinstance(store, DocumentStore)


def test_json_round_trip_and_revision(store: DocumentStore) -> None:
    value = {"b": [1, 2.5, None, True], "a": {"é": "x", "n": -0.0}}
    revision = store.write_json("d/board.json", value)
    assert store.read_json("d/board.json") == value
    assert revision == store.revision("d/board.json") == revision_of(value)
    assert store.names() == ["d/board.json"]


def test_json_revision_is_of_the_value_not_of_a_spelling(store: DocumentStore) -> None:
    first = store.write_json("a.json", {"x": 1, "y": [1, 2]})
    second = store.write_json("b.json", {"y": (1, 2), "x": 1})
    assert first == second
    assert store.read_json("b.json") == {"x": 1, "y": [1, 2]}


def test_what_is_read_is_a_copy(store: DocumentStore) -> None:
    store.write_json("a.json", {"rows": [1]})
    store.read_json("a.json")["rows"].append(2)
    assert store.read_json("a.json") == {"rows": [1]}


def test_bytes_round_trip(store: DocumentStore) -> None:
    data = b"\x00\xff line\n"
    revision = store.write_bytes("d/out/gerbers.zip", data)
    assert store.read_bytes("d/out/gerbers.zip") == data
    assert revision == store.revision("d/out/gerbers.zip") == revision_of(data)


def test_the_name_says_json_or_bytes(store: DocumentStore) -> None:
    with pytest.raises(BadName):
        store.write_bytes("a.json", b"{}")
    with pytest.raises(BadName):
        store.write_json("a.txt", {})
    with pytest.raises(BadDocument):
        store.write_bytes("a.txt", "text")  # type: ignore[arg-type]
    store.write_json("a.json", 1)
    with pytest.raises(BadName):
        store.read_bytes("a.json")


@pytest.mark.parametrize(
    "value",
    [
        {1: "int key"},
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": {1, 2}},
        {"x": b"b"},
    ],
)
def test_a_value_json_would_change_is_refused(
    store: DocumentStore, value: object
) -> None:
    with pytest.raises(BadDocument):
        store.write_json("a.json", value)
    assert store.names() == []


@pytest.mark.parametrize(
    "name",
    ["", "/abs.json", "../x.json", "a/../b.json", "a//b.json", ".hidden", "a/.b.json",
     "a/b.", "a\\b.json", "a b.json", "a/", "./a.json"],
)  # fmt: skip
def test_bad_names(store: DocumentStore, name: str) -> None:
    with pytest.raises(BadName):
        check_name(name)
    with pytest.raises(BadName):
        store.write_bytes(name, b"x")
    with pytest.raises(BadName):
        store.revision(name)


def test_missing(store: DocumentStore) -> None:
    assert store.revision("no.json") is None
    with pytest.raises(DocumentMissing, match=r"no\.json"):
        store.read_json("no.json")
    with pytest.raises(DocumentMissing):
        store.read_bytes("no.txt")
    with pytest.raises(DocumentMissing):
        store.delete("no.txt")


def test_expect_is_compare_and_swap(store: DocumentStore) -> None:
    first = store.write_json("a.json", {"n": 1}, expect=None)
    with pytest.raises(RevisionConflict) as absent:
        store.write_json("a.json", {"n": 2}, expect=None)
    assert (absent.value.expected, absent.value.found) == (None, first)
    second = store.write_json("a.json", {"n": 2}, expect=first)
    with pytest.raises(RevisionConflict) as moved:
        store.write_json("a.json", {"n": 3}, expect=first)
    assert (moved.value.expected, moved.value.found) == (first, second)
    assert store.read_json("a.json") == {"n": 2}
    with pytest.raises(RevisionConflict):
        store.write_bytes("b.txt", b"x", expect="0" * 64)
    assert store.revision("b.txt") is None
    with pytest.raises(RevisionConflict):
        store.delete("a.json", expect=first)
    store.delete("a.json", expect=second)
    assert store.names() == []
    with pytest.raises(TypeError):
        store.write_json("a.json", {}, expect=7)
    assert store.write_json("a.json", {}, expect=ANY)


def test_names_by_prefix_and_delete(store: DocumentStore) -> None:
    for name in (
        "b/checks/0002.json",
        "b/checks/0001.json",
        "b/board.json",
        "a/board.json",
    ):
        store.write_json(name, {})
    store.write_bytes("b/notes.jsonl", b"")
    assert store.names("b/checks/") == ["b/checks/0001.json", "b/checks/0002.json"]
    assert store.names("b/") == [
        "b/board.json",
        "b/checks/0001.json",
        "b/checks/0002.json",
        "b/notes.jsonl",
    ]
    assert store.read_bytes("b/notes.jsonl") == b""
    store.delete("b/checks/0001.json")
    store.delete("b/checks/0002.json")
    assert store.names("b/checks/") == []
    assert store.names() == ["a/board.json", "b/board.json", "b/notes.jsonl"]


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


# --- what only a directory shows -------------------------------------------


def test_directory_layout_and_what_it_ignores(tmp_path: Path) -> None:
    root = tmp_path / "designs"
    with pytest.raises(FileNotFoundError):
        DirectoryStore(root)
    store = DirectoryStore(root, create=True)
    store.write_json("nano/board.json", {"b": 1, "a": [1, 2]})
    store.write_bytes("nano/main.py", b"x = 1\n")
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
    store.write_json("nano/checks/0001.json", {})
    store.delete("nano/checks/0001.json")
    assert not (root / "nano/checks").exists()
    assert (root / "nano").is_dir()


def test_directory_reads_a_file_a_person_edited(tmp_path: Path) -> None:
    store = DirectoryStore(tmp_path, create=True)
    before = store.write_json("d/board.json", {"title": "a", "n": [1, 2]})
    path = tmp_path / "d/board.json"
    # Respelled, same value: the same revision.
    path.write_text('{ "n": [1,\n 2], "title": "a" }', encoding="utf-8")
    assert store.revision("d/board.json") == before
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
        store.write_json("link/new.json", {})
    assert store.names() == []
    assert not (outside / "new.json").exists()


def test_the_store_module_imports_nothing_of_precis() -> None:
    """The store is the bottom of the kernel half: standard library only."""
    tree = ast.parse(Path(docstore.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= set(sys.stdlib_module_names), imported - set(
        sys.stdlib_module_names
    )
