"""A pcb design as a set of named documents: the form, its loader and writer.

``docs/design-files.md`` is the description for people;
``data/design-files.schema.json`` is the schema, and the loader and the
writer here check every document against it. This module imports nothing of
precis: it needs :mod:`precis_pcb.docstore` and, for one command only, the
board-script API ``precis_geom.pcb``.

The documents of the design ``<slug>``, all under the prefix ``<slug>/``:

==================  ====================================================
``board.json``      the authored design: title, the ``put`` batch
                    without poses and, when the design has them, the
                    claimed phase and the fold lines. The source of truth.
``placement.json``  the pose of each placed part, the fixed copper and,
                    when a placer ran, the summary of its last run.
``main.py``         optional: the board script ``board.json`` was built by.
``trace.json``      optional: the construction trace of the board script.
``parts.json``      optional: catalogue description, parameters and Basic flag.
``footprints.json`` optional: the catalogue footprints the design uses.
``routes.json``     optional, derived: the router's output and the
                    revision it was computed for.
``checks/<n>.json`` one check run each, with the revision it judges.
``snapshots/<n>.json``  resolved netlists.
``notes.jsonl``     design notes, one JSON object per line.
``log.jsonl``       operation log on a store without history.
``head.json``       the change number and the revisions it left.
``order.json``      optional: the record of an order placed with a
                    fabricator.
``archive/...``     optional: what a design had where it lived before,
                    kept and not read (:func:`write_archive`).
==================  ====================================================

Anything else under the prefix (``out/`` with the fabrication files, what a
person keeps there) is left alone.

The **revision** of a design is :func:`design_revision`: a hash of
``board.json``, ``placement.json`` and, when present, ``trace.json``.
``routes.json`` and each check name
the revision they belong to (``for``); when that is not the current one they
are stale. Every check also names the routes present when it ran (``routes``, the
:func:`content_hash` of ``routes.json``, or null) and is stale when they are no
longer those. That is the whole of the consistency rule between documents,
so each state on the way of a design that is written document by document
can be read. :func:`write_design` gives the documents to the store as one
unit all the same (``DocumentStore.apply``), each with the state it
expects to replace.

Run ``python -m precis_pcb.design_files --help`` for the two commands:
``from-script`` (a board script to a design) and ``show``.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from precis_pcb.docstore import (
    ANY,
    BadDocument,
    Delete,
    DirectoryStore,
    Document,
    DocumentMissing,
    DocumentStore,
    MemoryStore,
    RevisionConflict,
    Write,
    canonical_json,
    check_name,
    is_json_name,
)

__all__ = [
    "BATCH_KEYS",
    "FORM",
    "POSE_KEYS",
    "Design",
    "DesignError",
    "content_hash",
    "design_from_batch",
    "design_from_script",
    "design_revision",
    "join_batch",
    "list_designs",
    "load_design",
    "main",
    "remove_design",
    "round_trip",
    "split_batch",
    "validate",
    "write_archive",
    "write_design",
]

#: The version of the form. A document says which form it is written in.
FORM = 1

BOARD = "board.json"
PLACEMENT = "placement.json"
SCRIPT = "main.py"
TRACE = "trace.json"
FOOTPRINTS = "footprints.json"
PARTS = "parts.json"
ROUTES = "routes.json"
NOTES = "notes.jsonl"
LOG = "log.jsonl"
HEAD = "head.json"
DESIGN_DOCUMENTS = (BOARD, PLACEMENT, TRACE, SCRIPT, FOOTPRINTS, PARTS, ROUTES)
ORDER = "order.json"
CHECKS = "checks/"
SNAPSHOTS = "snapshots/"
#: Documents under this prefix are kept and not read: :func:`load_design`
#: does not open them, :func:`write_design` does not touch them, and the
#: revision does not cover them.
ARCHIVE = "archive/"

#: The sections of a batch (``Board.to_batch()``, ``put(kind='pcb')``).
BATCH_KEYS = (
    "components",
    "nets",
    "connections",
    "features",
    "planes",
    "footprints",
    "net_classes",
    "roles",
    "generators",
    "measures",
    "meta",
    "profile",
)
#: What of a ``components[]`` row is its pose and lives in placement.json.
POSE_KEYS = ("x", "y", "rot", "layer", "fixed")

_NUMBERED = re.compile(r"(\d+)\.json\Z")


class DesignError(ValueError):
    """A document of a design is not in the form, or the design is not
    there. The message names the document and the place in it."""


# --- the schema -----------------------------------------------------------


@cache
def _schema() -> dict[str, Any]:
    text = (
        resources.files("precis_pcb")
        .joinpath("data", "design-files.schema.json")
        .read_text(encoding="utf-8")
    )
    return json.loads(text)


_TYPES: dict[str, Any] = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _is(value: Any, name: str) -> bool:
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def _problems(value: Any, schema: dict[str, Any], where: str) -> list[str]:
    """What of ``value`` is not as ``schema`` says. Knows the keywords the
    schema file uses: $ref, type, const, enum, not, pattern, minLength,
    required, properties, additionalProperties, propertyNames, items."""
    if "$ref" in schema:
        target = schema["$ref"].removeprefix("#/$defs/")
        return _problems(value, _schema()["$defs"][target], where)
    out: list[str] = []
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(value, n) for n in names):
            return [f"{where}: {' or '.join(names)} expected, got {_kind(value)}"]
    if "const" in schema and value != schema["const"]:
        out.append(f"{where}: must be {schema['const']!r}, is {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if "not" in schema and not _problems(value, schema["not"], where):
        out.append(f"{where}: {value!r} is not allowed here")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{where}: {value!r} does not match {schema['pattern']}")
        if len(value) < schema.get("minLength", 0):
            out.append(f"{where}: must not be empty")
    if isinstance(value, dict):
        out += [
            f"{where}: {k!r} is missing"
            for k in schema.get("required", ())
            if k not in value
        ]
        known = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        names = schema.get("propertyNames")
        for key, member in value.items():
            if names is not None and _problems(key, names, where):
                out.append(f"{where}: the key {key!r} is not allowed here")
            if key in known:
                out += _problems(member, known[key], f"{where}.{key}")
            elif extra is False:
                out.append(f"{where}: unknown key {key!r}")
            elif isinstance(extra, dict):
                out += _problems(member, extra, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            out += _problems(item, schema["items"], f"{where}[{index}]")
    return out


def _kind(value: Any) -> str:
    for name in ("null", "boolean", "number", "string", "array", "object"):
        if _is(value, name):
            return name
    return type(value).__name__


def validate(document: Any, kind: str, name: str = "") -> None:
    """Check one document against the entry ``kind`` of the schema
    (``board``, ``placement``, ``trace``, ``routes``, ``check``, ``snapshot``,
    ``footprints``, ``parts``, ``note``, ``change``, ``head``, ``order``, ``archive``).
    :class:`DesignError` names up to five of the problems."""
    problems = _problems(document, {"$ref": f"#/$defs/{kind}"}, name or kind)
    if kind == "head" and not problems:
        n = document["n"]
        label = name or kind
        if n < 1 or not 0 <= document["state"] <= n:
            problems.append(f"{label}: n starts at 1 and state must be between 0 and n")
        if min(document["checks"], document["snapshots"]) < 0:
            problems.append(f"{label}: checks and snapshots must be non-negative")
        if (document["previous"] is None) != (n == 1):
            problems.append(
                f"{label}: only the first head has a null previous revision"
            )
        if n != 1 and "base" in document:
            problems.append(f"{label}: only the first head can have a base")
    if problems:
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        raise DesignError("; ".join(problems[:5]) + more)


# --- the design in memory -------------------------------------------------


def split_batch(
    batch: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """A batch as (the batch without poses, the poses by refdes).
    :func:`join_batch` is the inverse. The input is not changed."""
    board = copy.deepcopy(batch)
    poses: dict[str, dict[str, Any]] = {}
    for row in board.get("components") or []:
        pose = {key: row.pop(key) for key in POSE_KEYS if key in row}
        if pose:
            refdes = str(row.get("refdes"))
            if refdes in poses:
                raise DesignError(f"two components are named {refdes!r}")
            poses[refdes] = pose
    return board, poses


def join_batch(
    board: dict[str, Any], poses: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """The batch with each pose back in its component row: what
    ``put(kind='pcb')`` takes. A pose for a refdes the batch does not have
    is an error: it would be lost."""
    batch = copy.deepcopy(board)
    left = dict(poses)
    for row in batch.get("components") or []:
        row.update(copy.deepcopy(left.pop(str(row.get("refdes")), {})))
    if left:
        raise DesignError(
            f"{PLACEMENT} has a pose for {sorted(left)}, which {BOARD} does not have"
        )
    return batch


def content_hash(document: Any) -> str:
    """The SHA-256 of the canonical JSON of a document: the same for the
    same value, however and wherever it is stored."""
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


def design_revision(
    board: dict[str, Any],
    placement: dict[str, Any],
    trace: dict[str, Any] | None = None,
) -> str:
    """Hash the canonical board, placement and optional trace, joined by newlines."""
    text = canonical_json(board) + "\n" + canonical_json(placement)
    if trace is not None:
        text += "\n" + canonical_json(trace)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Design:
    """One design, loaded. ``board`` is the batch without poses; the poses
    are in ``poses``. :meth:`batch` joins them. ``routes``, each of
    ``checks`` and each of ``snapshots`` is the content of its document
    without the ``form`` key."""

    slug: str
    title: str
    board: dict[str, Any]
    poses: dict[str, dict[str, Any]] = field(default_factory=dict)
    fixed_copper: list[dict[str, Any]] = field(default_factory=list)
    script: str | None = None
    footprints: dict[str, Any] | None = None
    #: Catalogue facts, without form; outside the design revision.
    parts: dict[str, Any] | None = None
    #: Stored generator output; in board.json and in the revision.
    generated: dict[str, Any] | None = None
    routes: dict[str, Any] | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)
    snapshots: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    log: list[dict[str, Any]] = field(default_factory=list)
    #: The phase the author claims for the design (``netlist``, ``placed``,
    #: ``routed``, ``fab``). None: no claim, the phase is derived.
    phase: str | None = None
    #: The summary of the last placer run, when a placer wrote the poses.
    last_place: dict[str, Any] | None = None
    #: The lines a flexible board folds along. Part of ``board.json`` and so
    #: of the revision: they say what the board is. None: it has none.
    fold_lines: list[Any] | None = None
    #: What the board row says of the board beside the batch: the keys of
    #: its ``meta`` that the form gives no other place (the fabrication
    #: process, the sides parts may be placed on, the stackup preset). Part
    #: of ``board.json`` and so of the revision. None: there is none.
    board_meta: dict[str, Any] | None = None
    #: ``order.json`` without ``form``: the record of an order placed with
    #: a fabricator (``jlc_order``). It is written when the order is placed
    #: and does not change the board, so the revision does not cover it.
    order: dict[str, Any] | None = None
    #: Not content: the store's revision of each document of the design, by
    #: its name below ``<slug>/``, as :func:`load_design` read them or
    #: :func:`write_design` wrote them last. None: neither happened.
    #: :func:`write_design` expects to find these states again.
    stored: dict[str, str] | None = field(default=None, compare=False, repr=False)

    #: The head as loaded or last written. Like stored, it is bookkeeping.
    head: dict[str, Any] | None = field(default=None, compare=False, repr=False)

    #: The construction trace as written by precis_geom.trace_schema.
    trace: dict[str, Any] | None = None

    def batch(self) -> dict[str, Any]:
        """The component rows, including any maker bindings, rejoined with their poses."""
        return join_batch(self.board, self.poses)

    def board_document(self) -> dict[str, Any]:
        document = {"form": FORM, "title": self.title, "batch": self.board}
        if self.generated is not None:
            document["generated"] = self.generated
        if self.phase is not None:
            document["phase"] = self.phase
        if self.fold_lines is not None:
            document["fold_lines"] = self.fold_lines
        if self.board_meta is not None:
            document["board_meta"] = self.board_meta
        return document

    def order_document(self) -> dict[str, Any] | None:
        return None if self.order is None else {"form": FORM, **self.order}

    def placement_document(self) -> dict[str, Any]:
        document = {
            "form": FORM,
            "poses": self.poses,
            "fixed_copper": self.fixed_copper,
        }
        if self.last_place is not None:
            document["last_place"] = self.last_place
        return document

    def routes_document(self) -> dict[str, Any] | None:
        return None if self.routes is None else {"form": FORM, **self.routes}

    def revision(self) -> str:
        return design_revision(
            self.board_document(), self.placement_document(), self.trace
        )

    def stale(self) -> list[str]:
        """The derived documents that do not belong to the design as it is:
        ``routes.json`` when it is of another revision, and each check
        (named by its run) that is of another revision or judged other
        routes."""
        now = self.revision()
        routes = self.routes_document()
        routed = None if routes is None else content_hash(routes)
        out = [ROUTES] if routes is not None and routes.get("for") != now else []
        for check in self.checks:
            judged = check.get("routes")
            if check.get("for") != now or judged != routed:
                out.append(f"{CHECKS}{check['run']}")
        return out


def design_from_batch(slug: str, title: str, batch: dict[str, Any]) -> Design:
    """A design with the authored documents only, from a batch."""
    board, poses = split_batch(batch)
    return Design(slug=slug, title=title, board=board, poses=poses)


# --- reading and writing ----------------------------------------------------


def _slug(slug: str) -> str:
    try:
        check_name(slug)
    except ValueError as exc:
        raise DesignError(f"not a design name: {exc}") from None
    if "/" in slug:
        raise DesignError(f"a design name is one path segment, got {slug!r}")
    return slug


def _lines(data: bytes, kind: str, name: str) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise DesignError(f"{name}:{number} is not JSON: {exc}") from None
        validate(row, kind, f"{name}:{number}")
        rows.append(row)
    return rows


def _jsonl(rows: list[dict[str, Any]], kind: str, name: str) -> bytes:
    out = []
    for number, row in enumerate(rows, 1):
        validate(row, kind, f"{name}:{number}")
        out.append(canonical_json(row) + "\n")
    return "".join(out).encode("utf-8")


def _numbered(store: DocumentStore, prefix: str) -> list[tuple[int, str]]:
    found = []
    for name in store.names(prefix):
        hit = _NUMBERED.match(name[len(prefix) :])
        if hit:
            found.append((int(hit.group(1)), name))
    return sorted(found)


def list_designs(store: DocumentStore) -> list[str]:
    """The designs of a store: every ``<slug>`` with a ``<slug>/board.json``."""
    return sorted(
        name[: -len(BOARD) - 1]
        for name in store.names()
        if name.endswith("/" + BOARD) and name.count("/") == 1
    )


def _stored_revision(
    store: DocumentStore, prefix: str
) -> tuple[str | None, dict[str, str | None]]:
    """The design revision as stored (None: there is no ``board.json``) and
    the store's revisions of the documents it was taken of, each read
    with its content in one call."""
    found: dict[str, str | None] = {}
    values: dict[str, Any] = {}
    for local in (BOARD, PLACEMENT, TRACE):
        try:
            document = store.read(prefix + local)
        except DocumentMissing:
            found[local] = None
        else:
            found[local], values[local] = document.revision, document.json
    if BOARD not in values:
        return None, found
    placement = values.get(PLACEMENT, {"form": FORM, "poses": {}, "fixed_copper": []})
    return design_revision(values[BOARD], placement, values.get(TRACE)), found


def load_design(store: DocumentStore, slug: str) -> Design:
    """Read the design ``slug`` and check every document against the form.
    A design is there when its ``board.json`` is; every other document may
    be absent. The design keeps the store's revision of each document it
    was read from (``stored``): :func:`write_design` expects to find them
    again."""
    prefix = _slug(slug) + "/"
    stored: dict[str, str] = {}

    def read(name: str) -> Document | None:
        try:
            document = store.read(prefix + name)
        except DocumentMissing:
            return None
        stored[name] = document.revision
        return document

    def optional(name: str, kind: str) -> Any:
        document = read(name)
        if document is None:
            return None
        validate(document.json, kind, prefix + name)
        return document.json

    def content(document: dict[str, Any] | None) -> dict[str, Any] | None:
        if document is None:
            return None
        return {key: value for key, value in document.items() if key != "form"}

    def text(name: str) -> bytes | None:
        document = read(name)
        return None if document is None else document.data

    head = optional(HEAD, "head")
    try:
        board = optional(BOARD, "board")
    except BadDocument as exc:
        raise DesignError(str(exc)) from None
    if board is None:
        raise DesignError(f"no design {slug!r}: there is no {prefix}{BOARD}")
    placement = optional(PLACEMENT, "placement") or {"poses": {}, "fixed_copper": []}
    script, notes, log = text(SCRIPT), text(NOTES), text(LOG)
    design = Design(
        slug=slug,
        title=board["title"],
        head=head,
        board=board["batch"],
        poses=placement["poses"],
        fixed_copper=placement["fixed_copper"],
        script=script.decode("utf-8") if script is not None else None,
        trace=optional(TRACE, "trace"),
        footprints=optional(FOOTPRINTS, "footprints"),
        parts=content(optional(PARTS, "parts")),
        generated=board.get("generated"),
        routes=content(optional(ROUTES, "routes")),
        notes=_lines(notes, "note", prefix + NOTES) if notes else [],
        log=_lines(log, "change", prefix + LOG) if log else [],
        phase=board.get("phase"),
        last_place=placement.get("last_place"),
        fold_lines=board.get("fold_lines"),
        board_meta=board.get("board_meta"),
        order=content(optional(ORDER, "order")),
    )
    for family, kind, into in (
        (CHECKS, "check", design.checks),
        (SNAPSHOTS, "snapshot", design.snapshots),
    ):
        for _, name in _numbered(store, prefix + family):
            document = optional(name[len(prefix) :], kind)
            if document is not None:  # None: removed since it was listed
                into.append(content(document))
    design.batch()  # every pose belongs to a component
    design.stored = stored
    return design


def _own(store: DocumentStore, prefix: str) -> list[str]:
    """The documents of the form the store has under ``prefix``, by their
    name below it: not the archive, not a document of another kind."""
    ours = {*DESIGN_DOCUMENTS, NOTES, LOG, ORDER, HEAD}
    there = []
    for name in store.names(prefix):
        local = name[len(prefix) :]
        numbered = any(
            local.startswith(f) and _NUMBERED.match(local[len(f) :])
            for f in (CHECKS, SNAPSHOTS)
        )
        if local in ours or numbered:
            there.append(local)
    return there


def _expected_states(
    store: DocumentStore,
    design: Design,
    expect: Any,
    there: list[str],
    parent: Document | None,
) -> tuple[Callable[[str], Any], dict[str, Any] | None, str | None]:
    """The expected document revisions and the head this write extends."""
    prefix = design.slug + "/"
    previous = None if parent is None else parent.revision
    head = None if parent is None else parent.json
    if expect is ANY:
        return lambda local: ANY, head, previous
    if expect is not None and not isinstance(expect, str):
        raise TypeError("expect= is a design revision, None (must not exist) or ANY")
    at, found = _stored_revision(store, prefix)
    if at != expect:
        raise RevisionConflict(prefix + BOARD, expect, at)
    known = design.stored
    if known is not None and all(known.get(n) == found[n] for n in found):
        loaded = known.get(HEAD)
        return known.get, head if previous == loaded else design.head, loaded
    found[HEAD] = previous
    for local in there:
        if local not in found:
            found[local] = store.revision(prefix + local)
    return found.get, head, previous


def design_documents(documents: dict[str, str]) -> dict[str, str]:
    """The document revisions that undo puts back."""
    return {name: documents[name] for name in DESIGN_DOCUMENTS if name in documents}


def _log_bytes(store: DocumentStore, design: Design, name: str) -> bytes | None:
    """Keep the original bytes of existing lines, including an empty log."""
    if design.stored is not None and LOG in design.stored:
        try:
            original = store.read(name)
        except DocumentMissing:
            pass
        else:
            if original.revision == design.stored[LOG]:
                raw = original.data or b""
                rows = _lines(raw, "change", name)
                if canonical_json(design.log[: len(rows)]) == canonical_json(rows):
                    added = _jsonl(design.log[len(rows) :], "change", name)
                    if added and raw and not raw.endswith((b"\n", b"\r")):
                        raw += b"\n"
                    return raw + added
    return _jsonl(design.log, "change", name) if design.log else None


def _apply_with_head(
    store: DocumentStore, changes: list[Any], head: Write
) -> dict[str, str | None]:
    """Commit the head last. A competing delete can fail before its head is checked."""
    try:
        return store.apply([*changes, head])
    except DocumentMissing:
        found = store.revision(head.name)
        if found != head.expect:
            raise RevisionConflict(head.name, head.expect, found) from None
        raise


def write_design(
    store: DocumentStore,
    design: Design,
    *,
    expect: Any,
    op: str = "put",
    turn: str | None = None,
) -> str:
    """Write every document of the design and remove those of its documents
    the design no longer has (a deleted ``routes.json``, a check run that is
    gone), as one unit of the store. Returns the revision. When supplied,
    ``turn`` records the proposing chat turn on this change's head.

    ``expect`` says what the write replaces: :data:`ANY` whatever is there,
    None nothing (the design must not exist yet), or the design revision
    the stored design must be at. Otherwise
    :class:`~precis_pcb.docstore.RevisionConflict`, and nothing is written.

    With a revision expected, every document is also expected in the state
    it was read in. For a design that :func:`load_design` read from this
    store that is its state at the load: the write is refused when a
    document of the design was changed, added or removed since, also one
    the revision does not cover (a second check run, other routes). Of two
    writers that loaded the same design one is refused, whatever they
    changed. For a design that was not loaded from this store it is the
    state found when the revision was compared.

    The order of the unit matters on a store that is not atomic:
    ``board.json`` and ``placement.json``, the other documents, the
    removals, then ``log.jsonl`` and finally ``head.json``. An interrupted
    write can leave the design at its new revision with stale derived
    documents and the head still describing the preceding change.
    Between the first two it can leave a pose for a part the board no
    longer has; the loader refuses that design and names both documents."""
    prefix = _slug(design.slug) + "/"
    board, placement = design.board_document(), design.placement_document()
    validate(board, "board", prefix + BOARD)
    validate(placement, "placement", prefix + PLACEMENT)
    design.batch()

    wanted: dict[str, Any] = {BOARD: board, PLACEMENT: placement}
    if design.trace is not None:
        validate(design.trace, "trace", prefix + TRACE)
        wanted[TRACE] = design.trace
    if design.script is not None:
        wanted[SCRIPT] = design.script.encode("utf-8")
    if design.footprints is not None:
        validate(design.footprints, "footprints", prefix + FOOTPRINTS)
        wanted[FOOTPRINTS] = design.footprints
    if design.parts is not None:
        document = {"form": FORM, **design.parts}
        validate(document, "parts", prefix + PARTS)
        wanted[PARTS] = document
    routes = design.routes_document()
    if routes is not None:
        validate(routes, "routes", prefix + ROUTES)
        wanted[ROUTES] = routes
    for family, kind, rows in (
        (CHECKS, "check", design.checks),
        (SNAPSHOTS, "snapshot", design.snapshots),
    ):
        for number, row in enumerate(rows, 1):
            document = {"form": FORM, **row}
            name = f"{family}{number:04d}.json"
            validate(document, kind, prefix + name)
            wanted[name] = document
    if design.notes:
        wanted[NOTES] = _jsonl(design.notes, "note", prefix + NOTES)
    order = design.order_document()
    if order is not None:
        validate(order, "order", prefix + ORDER)
        wanted[ORDER] = order
    log = _log_bytes(store, design, prefix + LOG)

    try:
        parent = store.read(prefix + HEAD)
    except DocumentMissing:
        parent = None
    if parent is not None:
        validate(parent.json, "head", parent.name)
    there = _own(store, prefix)
    expected, old_head, previous = _expected_states(
        store, design, expect, there, parent
    )
    documents = {
        local: hashlib.sha256(content).hexdigest()
        if isinstance(content, bytes)
        else content_hash(content)
        for local, content in wanted.items()
        if "/" not in local
    }
    revision = design_revision(board, placement, design.trace)
    n = old_head["n"] + 1 if old_head else 1
    head = {
        "form": FORM,
        "n": n,
        "op": op,
        "state": n,
        "revision": revision,
        "documents": documents,
        "checks": len(design.checks),
        "snapshots": len(design.snapshots),
        "previous": previous,
    }
    if turn is not None:
        head["turn"] = turn
    if old_head:
        if design_documents(documents) == design_documents(old_head["documents"]):
            head["state"] = old_head["state"]
    elif BOARD in there:
        base = {}
        for local in DESIGN_DOCUMENTS:
            prior = store.revision(prefix + local) if expect is ANY else expected(local)
            if prior is not None:
                base[local] = prior
        head["base"] = base
        if design_documents(documents) == base:
            head["state"] = 0
    validate(head, "head", prefix + HEAD)

    changes: list[Write | Delete] = [
        Write(prefix + local, content, expect=expected(local))
        for local, content in wanted.items()
    ]
    changes += [
        Delete(prefix + local, expect=expected(local))
        for local in there
        if local not in wanted and local not in (LOG, HEAD)
    ]
    if log is not None:
        changes.append(Write(prefix + LOG, log, expect=expected(LOG)))
    elif LOG in there:
        changes.append(Delete(prefix + LOG, expect=expected(LOG)))
    made = _apply_with_head(store, changes, Write(prefix + HEAD, head, expect=previous))
    design.head = head
    design.stored = {
        name[len(prefix) :]: revision
        for name, revision in made.items()
        if revision is not None
    }
    return revision


def require_current_documents(store: DocumentStore, design: Design) -> list[str]:
    """List the design's documents, refusing any change since it was loaded."""
    assert design.stored is not None
    prefix = _slug(design.slug) + "/"
    there = _own(store, prefix)
    for local in sorted(set(there) | design.stored.keys()):
        expected = design.stored.get(local)
        found = store.revision(prefix + local)
        if found != expected:
            raise RevisionConflict(prefix + local, expected, found)
    return there


def remove_design(store: DocumentStore, slug: str, *, expect: Any) -> list[str]:
    """Remove the design ``slug``: its documents of the form, as one unit
    of the store. Returns the names removed, none when the store has no
    document of such a design.

    The archive stays (``<slug>/archive/``), and so does every document
    that is not of the form (an ``out/gerbers.zip``).

    ``expect``: a loaded design (checks every loaded document version),
    :data:`ANY`, or the design revision the stored design must be at (:class:`~precis_pcb.docstore.RevisionConflict` otherwise, and
    nothing is removed).

    ``board.json`` goes first. A design is there when its ``board.json``
    is, so on a store that is not atomic a process that dies in between
    leaves no design, and documents that belong to none; removing the
    design again removes those."""
    prefix = _slug(slug) + "/"
    expected: dict[str, Any] = {}
    if isinstance(expect, Design):
        if expect.slug != slug or expect.stored is None:
            raise ValueError("delete expects a design loaded from this slug")
        expected = expect.stored
        there = require_current_documents(store, expect)
    else:
        there = _own(store, prefix)
        if expect is not ANY:
            if not isinstance(expect, str):
                raise TypeError("expect= is a loaded design, a design revision or ANY")
            at, found = _stored_revision(store, prefix)
            if at != expect:
                raise RevisionConflict(prefix + BOARD, expect, at)
            expected = dict(found)
    first = [local for local in (BOARD, PLACEMENT) if local in there]
    order = [*first, *(local for local in there if local not in first)]
    store.apply(
        [Delete(prefix + local, expect=expected.get(local, ANY)) for local in order]
    )
    return [prefix + local for local in order]


def write_archive(
    store: DocumentStore,
    slug: str,
    documents: dict[str, dict[str, Any]],
    *,
    expect: Any,
) -> list[str]:
    """Replace the archive of the design ``slug``: the documents under
    ``<slug>/archive/``, as one unit of the store. ``documents`` maps a
    name below that prefix to a JSON object; each is written with ``form``,
    and an archived document that is not among them is removed. Returns the
    names written.

    ``expect``: :data:`ANY` to replace whatever archive is there, None when
    there must be none yet
    (:class:`~precis_pcb.docstore.RevisionConflict` otherwise). An archive
    has no revision of its own to expect.

    The archive holds what a design had where it lived before and what the
    form gives no meaning: :func:`load_design` does not read it,
    :func:`write_design` leaves it as it is, the revision does not cover
    it. It is there so that nothing is lost, not to be worked with."""
    if expect is not ANY and expect is not None:
        raise TypeError("expect= is ANY or None: an archive has no revision")
    prefix = _slug(slug) + "/" + ARCHIVE
    wanted: dict[str, dict[str, Any]] = {}
    for local, content in documents.items():
        name = check_name(prefix + local)
        if not is_json_name(name):
            raise DesignError(
                f"{name}: an archived document is JSON, its name ends in .json"
            )
        document = {"form": FORM, **content}
        validate(document, "archive", name)
        wanted[name] = document
    changes: list[Write | Delete] = [
        Write(name, document, expect=expect) for name, document in wanted.items()
    ]
    changes += [
        Delete(name, expect=expect)
        for name in store.names(prefix)
        if name not in wanted
    ]
    store.apply(changes)
    return sorted(wanted)


def round_trip(design: Design) -> Design:
    """The design written to a store in memory and read back from it: the
    proof that it survives the form, made before a store that keeps
    documents is touched. Every document passes the schema on the way in
    and on the way out, and each part of what comes back is what went in
    (:class:`DesignError` otherwise, naming the part)."""
    trial = MemoryStore()
    # a copy: what the trial store wrote is not what `design` is stored as
    write_design(trial, replace(design, stored=None, head=None), expect=None)
    back = load_design(trial, design.slug)
    back.stored = None
    back.head = None
    for part in fields(Design):
        if not part.compare:
            continue
        before, after = getattr(design, part.name), getattr(back, part.name)
        if canonical_json(before) != canonical_json(after):
            raise DesignError(
                f"{design.slug}: {part.name} does not survive the file form"
            )
    return back


# --- from a board script ----------------------------------------------------


def design_from_script(
    path: str | Path, *, slug: str | None = None, title: str | None = None
) -> Design:
    """Run the board script at ``path`` (its ``build()`` returns a
    ``precis_geom.pcb.Board``) and give the design: ``board.json`` is what
    ``build().to_batch()`` gave, ``main.py`` the script, and
    ``footprints.json`` the cache file beside the script when there is one.
    """
    path = Path(path)
    spec = importlib.util.spec_from_file_location(f"_design_script_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise DesignError(f"{path} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    build = getattr(module, "build", None)
    if not callable(build):
        raise DesignError(f"{path} has no build()")
    board = build()
    name = _slug(slug or str(getattr(board, "slug", "") or path.parent.name))
    design = design_from_batch(name, title or name, board.to_batch())
    design.script = path.read_text(encoding="utf-8")
    cache_file = path.parent / FOOTPRINTS
    if cache_file.is_file():
        design.footprints = json.loads(cache_file.read_text(encoding="utf-8"))
    return design


# --- the two commands -------------------------------------------------------


def _show(design: Design) -> str:
    batch = design.board
    lines = [
        f"{design.slug}: {design.title}",
        f"revision    {design.revision()}",
        f"phase       {design.phase or 'not claimed'}",
        f"components  {len(batch.get('components') or [])}"
        f" ({len(design.poses)} with a pose)",
        f"nets        {len(batch.get('nets') or [])}",
        f"connections {len(batch.get('connections') or [])}",
        f"fixed copper {len(design.fixed_copper)}",
        f"script      {'yes' if design.script is not None else 'no'}",
        f"footprints  {len((design.footprints or {}).get('footprints') or {})}",
        f"routes      {'no' if design.routes is None else len(design.routes['routes'])}",
        f"checks      {len(design.checks)}",
        f"snapshots   {len(design.snapshots)}",
        f"notes       {len(design.notes)}",
        f"log         {len(design.log)}",
    ]
    if design.fold_lines is not None:
        lines.append(f"fold lines  {len(design.fold_lines)}")
    if design.board_meta is not None:
        lines.append(f"board meta  {', '.join(sorted(design.board_meta))}")
    if design.order is not None:
        lines.append("order       recorded")
    stale = design.stale()
    if stale:
        lines.append("stale       " + ", ".join(stale))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m precis_pcb.design_files",
        description="A pcb design as files (docs/design-files.md).",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser(
        "from-script", help="run a board script and write its design under --root"
    )
    make.add_argument("script", help="the board script (it has a build())")
    make.add_argument("--root", required=True, help="the directory of designs")
    make.add_argument("--slug", help="the design's name (default: the board's)")
    make.add_argument("--title", help="the design's title (default: its name)")
    show = commands.add_parser(
        "show", help="load a design, check it, say what it holds"
    )
    show.add_argument("slug", nargs="?", help="the design (default: list them)")
    show.add_argument("--root", required=True, help="the directory of designs")
    args = parser.parse_args(argv)

    try:
        if args.command == "from-script":
            design = design_from_script(args.script, slug=args.slug, title=args.title)
            round_trip(design)
            store = DirectoryStore(args.root, create=True)
            write_design(store, design, expect=ANY)
            print(_show(load_design(store, design.slug)))
            return 0
        store = DirectoryStore(args.root)
        if args.slug is None:
            print("\n".join(list_designs(store)))
            return 0
        print(_show(load_design(store, args.slug)))
        return 0
    except (DesignError, BadDocument, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
