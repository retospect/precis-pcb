"""Named documents with revisions: what a pcb design is kept in.

A design is a handful of documents (:mod:`precis_pcb.design_files` says
which). This module is the interface they are read and written through, and
two implementations of it. It imports nothing of precis and nothing of the
rest of this package.

The interface, :class:`DocumentStore`:

- A document has a **name**: a relative POSIX path such as
  ``nano/board.json``. Segments are letters, digits, ``.``, ``_`` and ``-``,
  never start with a dot, and are never ``..``.
- A document is **JSON or bytes**, and the name says which: a name that ends
  in ``.json`` is a JSON document (any JSON value), every other name is
  bytes. A store keeps a JSON document as a value, not as text; how it is
  spelled at rest is the store's business.
- A document has a **revision**: an opaque string that names one state of
  the document and is another string after every change of its content. A
  write may name the revision it expects to replace (``expect=``); when
  the document is at another revision the write is refused with
  :class:`RevisionConflict` and nothing changes. ``expect=None`` means
  "must not exist yet". The two stores here use a hash of the content; a
  caller must not count on that (a store over database records would use
  the record's version).

Nothing in the interface is a file-system notion: no directories, no
modification times, no partial reads, no appending. :class:`DirectoryStore`
keeps the documents as files under a root directory.
:class:`MemoryStore` keeps them in a dict; it is the working copy a change
is tried in before it is written, and the second implementation that keeps
the first from leaking file-system behaviour into the callers. A store over
records of a database (JSON in a json column, bytes in a blob, the record's
version as the revision) fits the same interface and is not written.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable

__all__ = [
    "ANY",
    "BadDocument",
    "BadName",
    "DirectoryStore",
    "DocumentMissing",
    "DocumentStore",
    "MemoryStore",
    "RevisionConflict",
    "canonical_json",
    "check_name",
    "is_json_name",
    "readable_json",
    "revision_of",
]


class _Any:
    """The default of ``expect=``: replace whatever is there."""

    def __repr__(self) -> str:
        return "ANY"


#: ``expect=ANY``: write without comparing revisions.
ANY: Final = _Any()


class BadName(ValueError):
    """The name is not a relative path of plain segments."""


class BadDocument(ValueError):
    """The content is not what the name says: not a JSON value for a
    ``.json`` name (or one JSON cannot carry exactly), not bytes otherwise."""


class DocumentMissing(KeyError):
    """No document of that name."""

    def __str__(self) -> str:
        return f"no document {self.args[0]!r}"


class RevisionConflict(RuntimeError):
    """The document is not at the revision the write expected."""

    def __init__(self, name: str, expected: str | None, found: str | None) -> None:
        self.name, self.expected, self.found = name, expected, found
        was = "absent" if found is None else f"at {found[:12]}"
        want = "absent" if expected is None else f"at {expected[:12]}"
        super().__init__(f"{name!r} is {was}; the write expected it {want}")


_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\Z")


def check_name(name: str) -> str:
    """``name`` when it is a legal document name, else :class:`BadName`."""
    if not isinstance(name, str) or not name:
        raise BadName(f"a document name is a non-empty string, got {name!r}")
    for segment in name.split("/"):
        if not _SEGMENT.match(segment) or segment.endswith("."):
            raise BadName(
                f"{name!r}: each segment is letters, digits, '.', '_' or '-', "
                "does not start or end with a dot, and the path is relative"
            )
    return name


def is_json_name(name: str) -> bool:
    """A name that ends in ``.json`` names a JSON document."""
    return name.endswith(".json")


def _plain(value: Any, where: str) -> Any:
    """``value`` as JSON carries it: tuples become lists, and what JSON would
    change silently (a key that is not a string, a float that is not finite,
    any other type) is refused."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BadDocument(f"{where}: {value!r} is not a JSON number")
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v, f"{where}[{i}]") for i, v in enumerate(value)]
    if isinstance(value, dict):
        out = {}
        for key, v in value.items():
            if not isinstance(key, str):
                raise BadDocument(f"{where}: the key {key!r} is not a string")
            out[key] = _plain(v, f"{where}.{key}")
        return out
    raise BadDocument(f"{where}: {type(value).__name__} is not a JSON value")


def canonical_json(value: Any) -> str:
    """The one spelling of a JSON value that revisions are taken of: sorted
    keys, no spaces, non-ASCII characters as themselves. The same form as
    ``precis_geom.pcb.canonical_json``."""
    return json.dumps(
        _plain(value, "$"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


#: A list or an object is written on one line when it fits in this many
#: characters, indentation included.
_LINE = 100


def _one_line(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(", ", ": "),
        ensure_ascii=False,
        allow_nan=False,
    )


def _readable(value: Any, depth: int, out: list[str]) -> None:
    text = _one_line(value)
    if not isinstance(value, (dict, list)) or depth + len(text) <= _LINE:
        out.append(text)
        return
    pad = " " * (depth + 1)
    if isinstance(value, dict):
        out.append("{\n")
        keys = sorted(value)
        for i, key in enumerate(keys):
            out.append(f"{pad}{_one_line(key)}: ")
            _readable(value[key], depth + 1, out)
            out.append(",\n" if i < len(keys) - 1 else "\n")
        out.append(" " * depth + "}")
    else:
        out.append("[\n")
        for i, item in enumerate(value):
            out.append(pad)
            _readable(item, depth + 1, out)
            out.append(",\n" if i < len(value) - 1 else "\n")
        out.append(" " * depth + "]")


def readable_json(value: Any) -> str:
    """A JSON value as text a person can read and a diff can show: sorted
    keys, one member per line, and a list or an object on one line when it
    fits there. Ends with a newline. The same value always gives the same
    text."""
    out: list[str] = []
    _readable(_plain(value, "$"), 0, out)
    out.append("\n")
    return "".join(out)


def revision_of(content: Any) -> str:
    """The revision of a document's content: the SHA-256 of the bytes, or of
    the canonical JSON of the value. Whitespace and key order of a JSON
    document at rest do not change it."""
    if isinstance(content, (bytes, bytearray, memoryview)):
        data = bytes(content)
    else:
        data = canonical_json(content).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


@runtime_checkable
class DocumentStore(Protocol):
    """Named documents with revisions. See the module text for the rules."""

    def names(self, prefix: str = "") -> list[str]:
        """The names that start with ``prefix``, sorted."""
        ...

    def revision(self, name: str) -> str | None:
        """The document's revision, or None when there is none."""
        ...

    def read_json(self, name: str) -> Any:
        """The value of a JSON document. :class:`DocumentMissing`."""
        ...

    def read_bytes(self, name: str) -> bytes:
        """The content of a bytes document. :class:`DocumentMissing`."""
        ...

    def write_json(self, name: str, value: Any, *, expect: Any = ANY) -> str:
        """Replace a JSON document whole; returns the new revision."""
        ...

    def write_bytes(self, name: str, data: bytes, *, expect: Any = ANY) -> str:
        """Replace a bytes document whole; returns the new revision."""
        ...

    def delete(self, name: str, *, expect: Any = ANY) -> None:
        """Remove a document. :class:`DocumentMissing` when there is none."""
        ...


def _json_name(name: str) -> str:
    check_name(name)
    if not is_json_name(name):
        raise BadName(f"{name!r} is not a JSON document: its name must end in .json")
    return name


def _bytes_name(name: str) -> str:
    check_name(name)
    if is_json_name(name):
        raise BadName(f"{name!r} is a JSON document: write a value, not bytes")
    return name


def _bytes(name: str, data: Any) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BadDocument(f"{name!r}: bytes expected, got {type(data).__name__}")
    return bytes(data)


def _compare(name: str, expect: Any, found: str | None) -> None:
    if expect is ANY:
        return
    if expect is not None and not isinstance(expect, str):
        raise TypeError("expect= is a revision, None (must not exist) or ANY")
    if expect != found:
        raise RevisionConflict(name, expect, found)


class MemoryStore:
    """The documents in a dict. Nothing outlives the object."""

    def __init__(self) -> None:
        self._docs: dict[str, tuple[Any, str]] = {}

    def names(self, prefix: str = "") -> list[str]:
        return sorted(n for n in self._docs if n.startswith(prefix))

    def revision(self, name: str) -> str | None:
        found = self._docs.get(check_name(name))
        return found[1] if found else None

    def _read(self, name: str) -> Any:
        try:
            return self._docs[name][0]
        except KeyError:
            raise DocumentMissing(name) from None

    def read_json(self, name: str) -> Any:
        # a fresh copy: the caller may change what it was given
        return json.loads(self._read(_json_name(name)))

    def read_bytes(self, name: str) -> bytes:
        return bytes(self._read(_bytes_name(name)))

    def write_json(self, name: str, value: Any, *, expect: Any = ANY) -> str:
        text = canonical_json(value)
        _compare(_json_name(name), expect, self.revision(name))
        revision = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self._docs[name] = (text, revision)
        return revision

    def write_bytes(self, name: str, data: bytes, *, expect: Any = ANY) -> str:
        data = _bytes(_bytes_name(name), data)
        _compare(name, expect, self.revision(name))
        revision = revision_of(data)
        self._docs[name] = (data, revision)
        return revision

    def delete(self, name: str, *, expect: Any = ANY) -> None:
        found = self.revision(name)
        if found is None:
            raise DocumentMissing(name)
        _compare(name, expect, found)
        del self._docs[name]


class DirectoryStore:
    """The documents as files under ``root``, one file per document, the
    name as the path below it.

    A JSON document is written as :func:`readable_json`, so that a diff
    shows what changed; its revision is taken of the value, so editing the
    file by hand without changing the value changes nothing. A write goes to
    a temporary file beside the target and is renamed over it: a reader
    sees the old document or the new one, never half of one. Names that
    start with a dot are not documents (the temporary files, what
    a version-control tool keeps there). A name that a symbolic link would
    lead out of the root is refused, and such a file is not listed.

    ``expect=`` is compared and the file replaced under an exclusive lock
    on the root directory, so two writers through this class do not both win.
    Where the platform has no ``fcntl`` the comparison still happens, without
    the lock. An editor or a ``git checkout`` takes no lock: a caller that
    must not lose such a change passes the revision it read.
    """

    def __init__(self, root: str | os.PathLike[str], *, create: bool = False) -> None:
        self.root = Path(root)
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        if not self.root.exists():
            raise FileNotFoundError(f"no directory {str(self.root)!r}")
        if not self.root.is_dir():
            raise NotADirectoryError(f"{str(self.root)!r} is not a directory")
        self._real = self.root.resolve()

    def __repr__(self) -> str:
        return f"DirectoryStore({str(self.root)!r})"

    def _path(self, name: str) -> Path:
        path = self.root.joinpath(*check_name(name).split("/"))
        if not self._inside(path):
            raise BadName(f"{name!r} leads out of the root through a symbolic link")
        return path

    def _inside(self, path: Path) -> bool:
        return path.resolve().is_relative_to(self._real)

    def names(self, prefix: str = "") -> list[str]:
        found = []
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            below = Path(base).relative_to(self.root).as_posix()
            for file in files:
                name = file if below == "." else f"{below}/{file}"
                if not name.startswith(prefix) or not _legal(name):
                    continue
                path = Path(base, file)
                if path.is_symlink() and not self._inside(path):
                    continue
                found.append(name)
        return sorted(found)

    def revision(self, name: str) -> str | None:
        path = self._path(name)
        try:
            data = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return None
        if is_json_name(name):
            return revision_of(_parse(name, data))
        return revision_of(data)

    def read_json(self, name: str) -> Any:
        return _parse(name, self._data(_json_name(name)))

    def read_bytes(self, name: str) -> bytes:
        return self._data(_bytes_name(name))

    def _data(self, name: str) -> bytes:
        try:
            return self._path(name).read_bytes()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            raise DocumentMissing(name) from None

    def write_json(self, name: str, value: Any, *, expect: Any = ANY) -> str:
        text = readable_json(value)
        self._replace(_json_name(name), text.encode("utf-8"), expect)
        return revision_of(value)

    def write_bytes(self, name: str, data: bytes, *, expect: Any = ANY) -> str:
        data = _bytes(_bytes_name(name), data)
        self._replace(name, data, expect)
        return revision_of(data)

    def delete(self, name: str, *, expect: Any = ANY) -> None:
        path = self._path(name)
        with self._locked():
            found = self.revision(name)
            if found is None:
                raise DocumentMissing(name)
            _compare(name, expect, found)
            path.unlink()
        # leave no empty directory behind: a directory is not a document
        for parent in path.relative_to(self.root).parents:
            if str(parent) == ".":
                break
            with contextlib.suppress(OSError):
                (self.root / parent).rmdir()

    def _replace(self, name: str, data: bytes, expect: Any) -> None:
        path = self._path(name)
        with self._locked():
            _compare(name, expect, self.revision(name))
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=path.parent, prefix=".tmp-", suffix="-" + path.name
            )
            try:
                with os.fdopen(handle, "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                raise

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            import fcntl
        except ImportError:  # no fcntl on this platform: compare without a lock
            yield
            return
        lock = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
        finally:
            os.close(lock)  # closing it releases the lock


def _legal(name: str) -> bool:
    try:
        check_name(name)
    except BadName:
        return False
    return True


def _parse(name: str, data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadDocument(f"{name!r} is not JSON: {exc}") from None


def _refuse_constant(text: str) -> Any:
    raise ValueError(f"{text} is not a JSON number")
