"""The contract of a document store, as one function over a factory.

    check_store(make, api)

``make()`` gives a fresh, empty store. ``api`` is the module (or any
object) that holds what a caller needs beside the store: ``ANY``, ``Write``,
``Delete``, ``Document``, ``BadName``, ``BadDocument``, ``DocumentMissing``
and ``RevisionConflict``. Each check in :data:`CHECKS` is one rule, takes
``(store, api)`` and wants a store of its own.

The interface the checks hold a store to::

    atomic: bool
    names(prefix="") -> list[str]                 sorted
    revision(name) -> str | None                  None: no such document
    read(name) -> Document                        name, revision, json or data
    read_json(name) -> Any
    read_bytes(name) -> bytes
    write_json(name, value, *, expect) -> str     the new revision
    write_bytes(name, data, *, expect) -> str
    delete(name, *, expect) -> None
    apply(changes) -> dict[str, str | None]       Write and Delete, one unit

This file imports the standard library only and nothing of the package it
lies in, so that it is copied as it is to wherever a store is built. It
does not need pytest: a failed rule is an ``AssertionError``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = ["CHECKS", "check_store"]


def _raises(error: type[BaseException], call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:  # fmt: skip
    """The exception of kind ``error`` that the call raises; any other
    exception goes through, and no exception is a failure."""
    try:
        call(*args, **kwargs)
    except error as exc:
        return exc
    name = getattr(call, "__name__", repr(call))
    raise AssertionError(f"{name}{args!r} did not raise {error.__name__}")


def _state(store: Any) -> dict[str, Any]:
    """Every document of the store with its revision and content."""
    state = {}
    for name in store.names():
        document = store.read(name)
        state[name] = (document.revision, document.json, document.data)
    return state


def a_store_says_whether_a_unit_is_atomic(store: Any, api: Any) -> None:
    assert isinstance(store.atomic, bool)


def the_errors_are_of_these_kinds(store: Any, api: Any) -> None:
    assert issubclass(api.BadName, ValueError)
    assert issubclass(api.BadDocument, ValueError)
    assert issubclass(api.DocumentMissing, KeyError)
    assert issubclass(api.RevisionConflict, RuntimeError)


def json_is_read_as_it_was_written(store: Any, api: Any) -> None:
    value = {"b": [1, 2.5, None, True], "a": {"é": "x", "n": -0.0}}
    revision = store.write_json("d/board.json", value, expect=None)
    assert isinstance(revision, str) and revision
    assert store.read_json("d/board.json") == value
    document = store.read("d/board.json")
    assert isinstance(document, api.Document)
    assert document.name == "d/board.json"
    assert document.revision == revision == store.revision("d/board.json")
    assert document.json == value and document.data is None
    assert store.names() == ["d/board.json"]


def a_json_value_is_plain(store: Any, api: Any) -> None:
    # A tuple is a list, and the order of keys is not content.
    store.write_json("a.json", {"y": (1, 2), "x": 1}, expect=None)
    assert store.read_json("a.json") == {"x": 1, "y": [1, 2]}
    assert isinstance(store.read_json("a.json")["y"], list)
    # What is read is the caller's own: changing it changes no document.
    store.read_json("a.json")["y"].append(3)
    store.read("a.json").json["y"].append(3)
    assert store.read_json("a.json") == {"x": 1, "y": [1, 2]}
    # Any JSON value is a document, null too. The name says it is JSON; the
    # fields of what `read` gives cannot.
    store.write_json("null.json", None, expect=None)
    assert store.read_json("null.json") is None
    document = store.read("null.json")
    assert document.json is None and document.data is None
    for value in (0, "", [], False):
        store.write_json("v.json", value, expect=api.ANY)
        assert store.read_json("v.json") == value
        assert type(store.read_json("v.json")) is type(value)


def bytes_are_read_as_they_were_written(store: Any, api: Any) -> None:
    data = b"\x00\xff line\n"
    revision = store.write_bytes("d/out/gerbers.zip", data, expect=None)
    assert store.read_bytes("d/out/gerbers.zip") == data
    document = store.read("d/out/gerbers.zip")
    assert document.data == data and document.json is None
    assert document.revision == revision == store.revision("d/out/gerbers.zip")
    store.write_bytes("d/empty.txt", b"", expect=None)
    assert store.read_bytes("d/empty.txt") == b""
    assert store.read("d/empty.txt").data == b""


def the_name_says_json_or_bytes(store: Any, api: Any) -> None:
    _raises(api.BadName, store.write_bytes, "a.json", b"{}", expect=api.ANY)
    _raises(api.BadName, store.write_json, "a.txt", {}, expect=api.ANY)
    _raises(api.BadDocument, store.write_bytes, "a.txt", "text", expect=api.ANY)
    unit = [api.Write("a.txt", {"not": "bytes"}, expect=api.ANY)]
    _raises(api.BadDocument, store.apply, unit)
    assert store.names() == []
    store.write_json("a.json", 1, expect=None)
    store.write_bytes("a.txt", b"1", expect=None)
    _raises(api.BadName, store.read_bytes, "a.json")
    _raises(api.BadName, store.read_json, "a.txt")


def what_json_cannot_carry_is_refused(store: Any, api: Any) -> None:
    for value in (
        {1: "a key that is not a string"},
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": {1, 2}},
        {"x": b"bytes"},
        [object()],
    ):
        _raises(api.BadDocument, store.write_json, "a.json", value, expect=api.ANY)
        unit = [api.Write("a.json", value, expect=api.ANY)]
        _raises(api.BadDocument, store.apply, unit)
    assert store.names() == []


def a_name_is_a_relative_path_of_plain_segments(store: Any, api: Any) -> None:
    for name in (
        "",
        "/abs.json",
        "../x.json",
        "a/../b.json",
        "a//b.json",
        "a/",
        "./a.json",
        "a\\b.json",
        "a b.json",
        # a segment starts with a lower-case letter or a digit ...
        ".hidden",
        "a/.b.json",
        "_a.json",
        "-a.json",
        "a/_b.json",
        # ... does not end with a dot ...
        "a/b.",
        # ... and has no capital and no letter outside a to z.
        "A.json",
        "a/Readme.md",
        "ä.json",
    ):
        _raises(api.BadName, store.revision, name)
        _raises(api.BadName, store.read, name)
        _raises(api.BadName, store.delete, name, expect=api.ANY)
        content: Any = {} if name.endswith(".json") else b"x"
        unit = [api.Write(name, content, expect=api.ANY)]
        _raises(api.BadName, store.apply, unit)
    assert store.names() == []
    good = ["0", "a", "a.b-c_d/e1.json", "x/y/z.tar.gz"]
    for name in good:
        content = {} if name.endswith(".json") else b"x"
        store.apply([api.Write(name, content, expect=None)])
    assert store.names() == sorted(good)


def a_document_that_is_not_there(store: Any, api: Any) -> None:
    assert store.revision("no.json") is None
    missing = _raises(api.DocumentMissing, store.read, "no.json")
    assert "no.json" in str(missing)
    _raises(api.DocumentMissing, store.read_json, "no.json")
    _raises(api.DocumentMissing, store.read_bytes, "no.txt")
    _raises(api.DocumentMissing, store.delete, "no.txt", expect=api.ANY)


def every_change_says_what_it_expects(store: Any, api: Any) -> None:
    # `expect` has no default ...
    _raises(TypeError, store.write_json, "a.json", 1)
    _raises(TypeError, store.write_bytes, "a.txt", b"1")
    store.write_json("a.json", 1, expect=None)
    _raises(TypeError, store.delete, "a.json")
    _raises(TypeError, api.Write, "a.json", 2)
    _raises(TypeError, api.Delete, "a.json")
    # ... and is a revision, None or ANY.
    _raises(TypeError, store.write_json, "a.json", 2, expect=7)
    _raises(TypeError, store.delete, "a.json", expect=7)
    assert store.read_json("a.json") == 1


def expect_is_compare_and_swap(store: Any, api: Any) -> None:
    first = store.write_json("a.json", {"n": 1}, expect=None)
    absent = _raises(
        api.RevisionConflict, store.write_json, "a.json", {"n": 2}, expect=None
    )
    assert (absent.name, absent.expected, absent.found) == ("a.json", None, first)
    second = store.write_json("a.json", {"n": 2}, expect=first)
    assert second != first
    moved = _raises(
        api.RevisionConflict, store.write_json, "a.json", {"n": 3}, expect=first
    )
    assert (moved.expected, moved.found) == (first, second)
    assert store.read_json("a.json") == {"n": 2}
    # A revision is expected of a document that is not there.
    never = _raises(
        api.RevisionConflict, store.write_bytes, "b.txt", b"x", expect=first
    )
    assert (never.expected, never.found) == (first, None)
    assert store.revision("b.txt") is None
    _raises(api.RevisionConflict, store.delete, "a.json", expect=first)
    assert store.read_json("a.json") == {"n": 2}
    store.delete("a.json", expect=second)
    assert store.names() == []
    assert store.write_json("a.json", {}, expect=api.ANY)
    assert store.write_json("a.json", {"n": 1}, expect=api.ANY)
    store.delete("a.json", expect=api.ANY)
    assert store.names() == []


def a_revision_names_one_state(store: Any, api: Any) -> None:
    first = store.write_json("a.json", {"n": 1}, expect=None)
    assert store.revision("a.json") == first == store.read("a.json").revision
    second = store.write_json("a.json", {"n": 2}, expect=first)
    assert second != first
    assert store.revision("a.json") == second == store.read("a.json").revision
    one = store.write_bytes("a.txt", b"1", expect=None)
    two = store.write_bytes("a.txt", b"2", expect=one)
    assert two != one and store.revision("a.txt") == two


def names_are_listed_sorted_and_by_prefix(store: Any, api: Any) -> None:
    for name in (
        "b/checks/0002.json",
        "b/checks/0001.json",
        "b/board.json",
        "a/board.json",
    ):
        store.write_json(name, {}, expect=None)
    store.write_bytes("b/notes.jsonl", b"", expect=None)
    assert store.names("b/checks/") == ["b/checks/0001.json", "b/checks/0002.json"]
    assert store.names("b/") == [
        "b/board.json",
        "b/checks/0001.json",
        "b/checks/0002.json",
        "b/notes.jsonl",
    ]
    # A prefix is of the name, not of its segments.
    assert store.names("b/c") == ["b/checks/0001.json", "b/checks/0002.json"]
    assert store.names("c") == []
    store.delete("b/checks/0001.json", expect=api.ANY)
    store.delete("b/checks/0002.json", expect=api.ANY)
    assert store.names("b/checks/") == []
    assert store.names() == ["a/board.json", "b/board.json", "b/notes.jsonl"]


def a_unit_is_several_changes(store: Any, api: Any) -> None:
    assert store.apply([]) == {}
    old = store.write_json("d/a.json", 1, expect=None)
    gone = store.write_bytes("d/gone.txt", b"x", expect=None)
    made = store.apply(
        [
            api.Write("d/a.json", 2, expect=old),
            api.Write("d/new.txt", b"n", expect=None),
            api.Delete("d/gone.txt", expect=gone),
            api.Write("e/b.json", [1], expect=api.ANY),
        ]
    )
    assert set(made) == {"d/a.json", "d/new.txt", "d/gone.txt", "e/b.json"}
    assert made["d/gone.txt"] is None
    assert made["d/a.json"] != old
    for name in ("d/a.json", "d/new.txt", "e/b.json"):
        assert made[name] == store.revision(name)
    assert store.names() == ["d/a.json", "d/new.txt", "e/b.json"]
    assert store.read_json("d/a.json") == 2
    assert store.read_bytes("d/new.txt") == b"n"


def a_unit_that_is_refused_changes_nothing(store: Any, api: Any) -> None:
    kept = store.write_json("d/a.json", 1, expect=None)
    old = store.write_bytes("d/b.txt", b"a", expect=None)
    store.write_bytes("d/b.txt", b"b", expect=old)
    store.write_bytes("d/gone.txt", b"x", expect=None)
    before = _state(store)

    def first() -> list[Any]:
        # Changes that would be made if the unit were not checked whole.
        return [
            api.Write("d/a.json", 2, expect=kept),
            api.Write("d/new.json", {}, expect=None),
            api.Delete("d/gone.txt", expect=api.ANY),
        ]

    for error, last in (
        (api.RevisionConflict, api.Write("d/c.json", 1, expect=kept)),
        (api.RevisionConflict, api.Write("d/b.txt", b"c", expect=None)),
        (api.RevisionConflict, api.Delete("d/b.txt", expect=old)),
        (api.DocumentMissing, api.Delete("d/c.txt", expect=api.ANY)),
        (api.BadName, api.Write("d/C.json", 1, expect=api.ANY)),
        (api.BadName, api.Delete("../c.txt", expect=api.ANY)),
        (api.BadDocument, api.Write("d/c.json", {"x": float("nan")}, expect=api.ANY)),
        (api.BadDocument, api.Write("d/c.txt", "text", expect=api.ANY)),
        (TypeError, api.Write("d/c.json", 1, expect=7)),
        (TypeError, ("d/c.json", 1)),
        # No two changes of one unit name the same document.
        (ValueError, api.Write("d/a.json", 3, expect=api.ANY)),
        (ValueError, api.Delete("d/new.json", expect=api.ANY)),
    ):
        _raises(error, store.apply, [*first(), last])
        assert _state(store) == before, (error.__name__, last)
    # The same unit without its last change is made.
    store.apply(first())
    assert store.names() == ["d/a.json", "d/b.txt", "d/new.json"]
    assert store.read_json("d/a.json") == 2


def a_name_is_not_a_directory_of_another(store: Any, api: Any) -> None:
    # `a` and `a/b.json` are not both documents, in any store, so that any
    # set of documents can be kept as files in a directory.
    store.write_json("a/b.json", 1, expect=None)
    store.write_bytes("c", b"x", expect=None)
    store.write_json("p/q/r.json", 1, expect=None)
    before = _state(store)
    # Against the documents that are there, both ways and at any depth ...
    _raises(api.BadName, store.write_bytes, "a", b"x", expect=api.ANY)
    _raises(api.BadName, store.write_bytes, "a", b"x", expect=None)
    _raises(api.BadName, store.write_json, "c/d.json", 1, expect=api.ANY)
    _raises(api.BadName, store.write_bytes, "c/d/e.txt", b"x", expect=None)
    _raises(api.BadName, store.write_bytes, "p", b"x", expect=None)
    _raises(api.BadName, store.write_bytes, "p/q", b"x", expect=None)
    _raises(api.BadName, store.write_bytes, "p/q/r.json/s", b"x", expect=None)
    # ... and in a unit, of which then nothing is made.
    for clash in (
        api.Write("a", b"x", expect=None),
        api.Write("c/d.json", 1, expect=None),
    ):
        _raises(api.BadName, store.apply, [api.Write("z.json", 1, expect=None), clash])
        _raises(api.BadName, store.apply, [clash, api.Write("z.json", 1, expect=None)])
    # Against the other names the unit writes, in either order.
    below = api.Write("n/m.json", 1, expect=None)
    deep = api.Write("n/m/o/p.txt", b"x", expect=None)
    for above in (
        api.Write("n", b"x", expect=None),
        api.Write("n/m", b"x", expect=None),
    ):
        for other in (below, deep) if above.name == "n" else (deep,):
            _raises(api.BadName, store.apply, [above, other])
            _raises(api.BadName, store.apply, [other, above])
    # What is there counts as it is before the unit, also when the unit
    # removes it: no order of the changes makes such a unit legal.
    gone = api.Delete("c", expect=api.ANY)
    _raises(api.BadName, store.apply, [gone, api.Write("c/d.json", 1, expect=None)])
    _raises(api.BadName, store.apply, [api.Write("c/d.json", 1, expect=None), gone])
    gone = api.Delete("a/b.json", expect=api.ANY)
    _raises(api.BadName, store.apply, [gone, api.Write("a", b"x", expect=None)])
    assert _state(store) == before
    # A name that would be a directory, or would lie under a document, is
    # a legal name of a document that is not there.
    assert store.revision("a") is None
    assert store.revision("c/d.json") is None
    _raises(api.DocumentMissing, store.read, "p/q")
    _raises(api.DocumentMissing, store.delete, "c/d.json", expect=api.ANY)
    # In two units it is made.
    store.delete("c", expect=api.ANY)
    store.write_json("c/d.json", 1, expect=None)
    store.delete("a/b.json", expect=api.ANY)
    store.write_bytes("a", b"x", expect=None)
    assert store.names() == ["a", "c/d.json", "p/q/r.json"]
    # A name that only begins like another is no directory of it, and a
    # document that is there is written again.
    store.write_bytes("a.b", b"x", expect=None)
    store.write_bytes("a-b/c", b"x", expect=None)
    store.write_json("c.json", 1, expect=None)
    store.write_bytes("p/q/r", b"x", expect=None)
    store.write_json("c/d.json", 2, expect=api.ANY)
    store.apply(
        [
            api.Write("p/q/r.json", 2, expect=api.ANY),
            api.Write("p/q/s.json", 1, expect=None),
            api.Write("p/t.json", 1, expect=None),
        ]
    )
    assert store.names() == [
        "a",
        "a-b/c",
        "a.b",
        "c.json",
        "c/d.json",
        "p/q/r",
        "p/q/r.json",
        "p/q/s.json",
        "p/t.json",
    ]


#: The rules, each a function of ``(store, api)`` on a fresh store.
CHECKS: tuple[Callable[[Any, Any], None], ...] = (
    a_store_says_whether_a_unit_is_atomic,
    the_errors_are_of_these_kinds,
    json_is_read_as_it_was_written,
    a_json_value_is_plain,
    bytes_are_read_as_they_were_written,
    the_name_says_json_or_bytes,
    what_json_cannot_carry_is_refused,
    a_name_is_a_relative_path_of_plain_segments,
    a_document_that_is_not_there,
    every_change_says_what_it_expects,
    expect_is_compare_and_swap,
    a_revision_names_one_state,
    names_are_listed_sorted_and_by_prefix,
    a_unit_is_several_changes,
    a_unit_that_is_refused_changes_nothing,
    a_name_is_not_a_directory_of_another,
)


def check_store(make: Callable[[], Any], api: Any) -> None:
    """Hold a store to the contract: every rule of :data:`CHECKS`, each on
    a fresh store from ``make()``. An ``AssertionError`` names the first
    rule that does not hold."""
    for check in CHECKS:
        try:
            check(make(), api)
        except AssertionError as exc:
            raise AssertionError(f"{check.__name__}: {exc}") from exc
