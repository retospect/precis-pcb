"""Stored designs as design files: what ``precis pcb export-files`` runs.

Reads a design from the database through the plugin's store operations and
gives it in the file form (``docs/design-files.md``). It reads only: no
operation here writes to the database.

This is the adapter half. It needs a precis store; the form
(:mod:`precis_pcb.design_files`) and the document store
(:mod:`precis_pcb.docstore`) it writes through need nothing of precis.

What goes where is the table "In the database / In the files" of
``docs/design-files.md``. Three decisions are made here and nowhere else:

- ``board.json`` is the batch :func:`precis_pcb.board_script.board_batch`
  gives, the batch ``put(kind='pcb')`` takes, without what a run derived:
  the poses go to ``placement.json``, the planes the optimizer assigned
  (marked ``source``) and the summary of the last route run
  (``meta.last_route``) to ``routes.json``, the summary of the last
  placer run (``meta.last_place``) to ``placement.json``.
  :func:`stored_batch` puts them back, and :func:`export_design` writes
  nothing unless that gives the batch the database gave.
- The database has one state of a design and its routes are the routes of
  that state: ``routes.json`` is stamped with the revision of what is
  exported. A check run is stamped only when the database says it still
  describes the board (``pcb_drc_run_freshness``).
- Rows the database gives in no order (copper, fixed copper, planes) are
  sorted, so that a design that has not changed exports to the same
  documents and the same revision.

The documents above are the design as it is worked with. The export is also
a complete copy: under ``archive/`` it writes every row of every ``pcb_``
table that belongs to the design, with every column, what
``precis.design.history`` holds of it, and its ref row (:func:`_archive`).
Nothing reads the archive back; it is there so that what the form gives no
place (retired rows, netlist snapshots before the latest, the note beside a
route status, ids and times) is not only in a dump of the database.
:data:`NOT_EXPORTED` names the columns that go to no document.

A design that was deleted (its ref is retired) is exported as its archive
alone (:func:`export_retired`): the delete retired its rows, so the readers
of a design give nothing for it, and the archive has every row.
"""

from __future__ import annotations

import datetime
import decimal
from dataclasses import asdict, dataclass
from typing import Any

from precis.design import history
from precis_pcb import board_script, eyes, frames, generators
from precis_pcb.design_files import (
    ARCHIVE,
    BOARD,
    Design,
    DesignError,
    content_hash,
    design_from_batch,
    remove_design,
    round_trip,
    write_archive,
    write_design,
)
from precis_pcb.docstore import ANY, DocumentMissing, DocumentStore, canonical_json
from precis_pcb.rows import export_footprint_row

__all__ = [
    "NOT_EXPORTED",
    "Exported",
    "export_design",
    "export_retired",
    "retired_ids",
    "stored_batch",
    "stored_slugs",
]

#: More events than a design has: the reader wants a limit.
_ALL_EVENTS = 1_000_000

#: Keys of the ref's ``meta`` that a run wrote, with the document each goes to.
_ROUTE_SUMMARY = "last_route"
_PLACE_SUMMARY = "last_place"

#: Keys of the board row's ``meta`` that are exported as something else: the
#: authored phase (``board.json``), the profile (in the batch), the record
#: of an order (``order.json``), and the bookkeeping of check runs
#: (``checks/``). Every other key goes to ``board_meta`` of ``board.json``.
_BOARD_META_CARRIED = frozenset(
    {
        "phase",
        "profile",
        "jlc_order",
        "drc_runs_by_phase",
        "drc_revisions",
        "drc_scopes",
    }
)

#: The columns of ``pcb_`` tables that the export writes to no document, as
#: ``table.column``, each with the reason. Every other column of every
#: ``pcb_`` table is a key of the rows in ``archive/rows/<table>.json``.
#: ``tests/test_pcb_export_files.py`` holds both against the columns the
#: database has.
NOT_EXPORTED: dict[str, str] = {}

_NO_ROUTE = {
    "tree": [],
    "topology": [],
    "layer_assign": [],
    "status": "unrouted",
    "fail": None,
    "meta": {},
}


@dataclass(frozen=True)
class Exported:
    """What the export of one design wrote. ``slug``: its name in the
    files. ``revision``: of the design as written; None for a retired
    design, of which only the archive is written. ``stale``: the derived
    documents that do not describe the design as exported. ``left_out``:
    what the database holds of the design that no document carries: a
    ``pcb_`` table the archive does not know. It is empty unless the schema
    has a table this code was not written for. ``generators_behind``: the
    generators whose stored output is of an older version than the code,
    each as ``(name, generator, stored version, version of the code)``.
    ``not_in_board``: the live rows of this design that ``board.json`` does
    not carry, each as a sentence; the archive has them."""

    slug: str
    revision: str | None
    stale: tuple[str, ...]
    left_out: tuple[str, ...]
    generators_behind: tuple[tuple[str, str, int, int], ...] = ()
    not_in_board: tuple[str, ...] = ()


@dataclass
class _Stored:
    """What :func:`_read` found of one design."""

    design: Design
    #: The batch the database gave for it.
    batch: dict[str, Any]
    #: The documents of its archive, by their name below ``archive/``.
    archive: dict[str, dict[str, Any]]
    left_out: list[str]
    #: The live rows the batch does not carry, each as a sentence.
    not_in_board: list[str]


def _plain(value: Any) -> Any:
    """A value of a store reader as JSON carries it: a time as ISO 8601, a
    decimal as a float, a tuple as a list."""
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _plain(member) for key, member in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(member) for member in value]
    return value


def _sorted(rows: list[Any]) -> list[Any]:
    return sorted(rows, key=canonical_json)


def stored_slugs(store: Any) -> list[str]:
    """The slug of every live pcb design, sorted."""
    return sorted(str(ref.slug) for ref in store.list_refs(kind="pcb", limit=None))


def retired_ids(store: Any) -> list[int]:
    """The ref id of every retired pcb design, ascending. By id and not by
    slug: a later design of the same name takes the slug from a retired
    one, which then has none."""
    return [int(ref_id) for ref_id in store.pcb_retired_ref_ids()]


def _authored(batch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The stored batch without what a run derived, and what was taken out:
    ``planes`` (those marked ``source``), ``last_route``, ``last_place``."""
    batch = dict(batch)
    planes = batch.pop("planes", None) or []
    taken: dict[str, Any] = {"planes": _sorted([p for p in planes if "source" in p])}
    kept = _sorted([p for p in planes if "source" not in p])
    if kept:
        batch["planes"] = kept
    meta = dict(batch.pop("meta", None) or {})
    for key in (_ROUTE_SUMMARY, _PLACE_SUMMARY):
        if key in meta:
            taken[key] = meta.pop(key)
    if meta:
        batch["meta"] = meta
    return batch, taken


def _bind_features(
    batch: dict[str, Any], features: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    """The batch with no measure that names a feature by its number, and
    what was taken out.

    ``{"feature_id": n}`` is the number the database gave the feature, and a
    feature has none in the files. Such an operand is written as the point
    of its feature, ``{"point": [x, y]}``: what every engine reads it as
    (:func:`precis_pcb.eyes.bind_feature_operands`; a feature does not
    move). A measure that names a feature that is not there, or one without
    a position, resolves to nothing in the database; it is taken out of the
    batch, because a reader of the files that numbers its features could
    take the number for one of its own."""
    measures = batch.get("measures") or []
    kept = [
        measure
        for measure in eyes.bind_feature_operands(measures, features)
        if not any(
            isinstance(operand, dict) and "feature_id" in operand
            for operand in measure.get("operands") or []
        )
    ]
    if kept == measures:
        return batch, []
    batch = {key: value for key, value in batch.items() if key != "measures"}
    if kept:
        batch["measures"] = kept
    gone = len(measures) - len(kept)
    return batch, (
        [f"{gone} measure(s) that name a feature that is not there"] if gone else []
    )


def stored_batch(design: Design) -> dict[str, Any]:
    """The batch :func:`~precis_pcb.board_script.board_batch` gives for the
    design these documents were exported from, with its maker bindings.
    The poses are joined in and run results returned to their stored keys.
    The planes follow canonical JSON order."""
    batch = design.batch()
    routes = design.routes or {}
    planes = _sorted([*(batch.get("planes") or []), *(routes.get("planes") or [])])
    if planes:
        batch["planes"] = planes
    meta = dict(batch.get("meta") or {})
    if routes.get(_ROUTE_SUMMARY) is not None:
        meta[_ROUTE_SUMMARY] = routes[_ROUTE_SUMMARY]
    if design.last_place is not None:
        meta[_PLACE_SUMMARY] = design.last_place
    if meta:
        batch["meta"] = meta
    return batch


def _same_batch(one: dict[str, Any], other: dict[str, Any]) -> bool:
    def ordered(batch: dict[str, Any]) -> str:
        return canonical_json({**batch, "planes": _sorted(batch.get("planes") or [])})

    return ordered(one) == ordered(other)


def _footprints(store: Any, slug: str, instances: list[dict[str, Any]]) -> Any:
    """The document ``get(kind='pcb', view='footprints', format='json')``
    gives: the cached footprint of every catalogue part the design uses."""
    wanted = sorted(
        {str(i["part_lcsc"]).strip().upper() for i in instances if i.get("part_lcsc")}
    )
    if not wanted:
        return None
    found: dict[str, Any] = {}
    missing: list[str] = []
    for lcsc in wanted:
        row = store.part_footprint_get(lcsc)
        if row is None:
            missing.append(lcsc)
            continue
        try:
            found[lcsc] = export_footprint_row(lcsc, row)
        except ValueError as exc:
            raise DesignError(
                f"{slug}: the cached footprint of {lcsc} cannot be exported: {exc}"
            ) from exc
    document: dict[str, Any] = {"board": slug, "footprints": found}
    if missing:
        document["missing"] = missing
    return _plain(document)


def _routes(
    store: Any,
    ref_id: int,
    board_id: int | None,
    revision: str,
    taken: dict[str, Any],
) -> dict[str, Any] | None:
    """``routes.json``: the nets the router has touched (a net that is not
    listed is unrouted and has no sketch), the copper it produced, the
    planes it assigned and the summary of its last run. None when the
    design has none of them."""
    routes: dict[str, Any] = {}
    copper: list[Any] = []
    if board_id is not None:
        routes = {
            net: row
            for net, row in _plain(store.pcb_routes_get(ref_id)).items()
            if row != _NO_ROUTE
        }
        copper = _sorted(
            [
                _plain(row)
                for row in store.pcb_copper_list(board_id)
                if not row.get("fixed")
            ]
        )
    planes = taken["planes"]
    summary = taken.get(_ROUTE_SUMMARY)
    if not (routes or copper or planes or summary is not None):
        return None
    document = {"for": revision, "routes": routes, "copper": copper, "planes": planes}
    if summary is not None:
        document[_ROUTE_SUMMARY] = summary
    return document


def _checks(
    store: Any, ref_id: int, board: dict[str, Any], design: Design
) -> list[dict[str, Any]]:
    """One check per recorded run, oldest first. A run the database calls
    stale (the design changed since, or the run has no revision stamp) gets
    ``for: null``; every current run names the routes present when exported."""
    board_id = int(board["board_id"])
    by_phase = (board.get("meta") or {}).get("drc_runs_by_phase") or {}
    phase_of = {str(run): str(phase) for phase, run in sorted(by_phase.items())}
    revision = design.revision()
    routes = design.routes_document()
    checks = []
    for run in store.pcb_drc_runs_list(board_id):
        run_id = str(run["run_id"])
        fresh = store.pcb_drc_run_freshness(ref_id, run_id) or {"stale": True}
        current = not fresh["stale"]
        pads_only = run["pads_only"]
        checks.append(
            {
                "for": revision if current else None,
                "routes": content_hash(routes)
                if current and routes is not None
                else None,
                "run": run_id,
                "phase": phase_of.get(run_id),
                "scope": fresh.get("scope"),
                "pads_only": pads_only,
                "at": _plain(run["created_at"]),
                "findings": _plain(store.pcb_drc_findings_for_run(board_id, run_id)),
            }
        )
    return checks


def _board_meta(board: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    """What the board row says of the board beside the batch: every key of
    its ``meta`` that is not exported as something else and is not a copy
    of the same key of the batch's ``meta``. These are what the checker and
    the engines read off the board row (``process``, ``placement_sides``,
    ``stackup_preset`` and whatever a later version adds), so they go to
    ``board.json`` whole, by key."""
    mirrored = batch.get("meta") or {}
    return {
        key: value
        for key, value in sorted((board.get("meta") or {}).items())
        if key not in _BOARD_META_CARRIED
        and not (
            key in mirrored and canonical_json(mirrored[key]) == canonical_json(value)
        )
    }


def _history(store: Any, ref_id: int) -> dict[str, Any] | None:
    """``archive/history.json``: what ``precis.design.history`` holds of
    the design: its revisions (the operations of each), its checkpoints
    with their payloads, the record of the branch it is, the branches made
    off it, and the log of envelope revisions. None when there is none of
    them."""
    checkpoints = [
        history.load_checkpoint(store, ref_id, listed.label)
        for listed in history.list_checkpoints(store, ref_id)
    ]
    own = history.get_branch(store, ref_id)
    document = {
        "revisions": [asdict(row) for row in history.list_revisions(store, ref_id)],
        "checkpoints": [asdict(row) for row in checkpoints if row is not None],
        "branch": None if own is None else asdict(own),
        "branches": [
            asdict(row) for row in history.list_branches(store, parent_ref_id=ref_id)
        ],
        "envelope_revisions": history.revision_log(store, ref_id),
    }
    return _plain(document) if any(document.values()) else None


def _archive(store: Any, ref: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The documents of the design's archive, by their name below
    ``archive/``, and the ``pcb_`` tables of the database that are not in
    them.

    - ``rows/<table>.json``, one per ``pcb_`` table that has a row of the
      design: ``{table, rows}``, every row live or retired, every column
      but those in :data:`NOT_EXPORTED`, as ``pcb_archive_rows`` gives it;
    - ``history.json``: :func:`_history`, when there is any;
    - ``ref.json``: the row of the design in ``refs`` as the store gives
      it, with the ``ref_id`` the archived rows name.
    """
    ref_id = int(ref.id)
    tables = store.pcb_archive_rows(ref_id)
    documents: dict[str, dict[str, Any]] = {"ref.json": {"ref": _plain(asdict(ref))}}
    for table, rows in tables.items():
        if rows:
            documents[f"rows/{table}.json"] = {
                "table": table,
                "rows": [
                    {
                        column: value
                        for column, value in row.items()
                        if f"{table}.{column}" not in NOT_EXPORTED
                    }
                    for row in rows
                ],
            }
    past = _history(store, ref_id)
    if past is not None:
        documents["history.json"] = past
    unknown = [
        f"table {table}"
        for table in sorted(store.pcb_table_columns())
        if table not in tables
    ]
    return documents, unknown


def _log(store: Any, ref_id: int) -> list[dict[str, Any]]:
    """The events precis recorded for the design, oldest first, each as a
    line of ``log.jsonl``."""
    lines = []
    # Newest first from the reader.
    for event in reversed(store.events_for(ref_id, limit=_ALL_EVENTS)):
        line: dict[str, Any] = {
            "op": str(event.event),
            "source": event.source,
            "at": _plain(event.ts),
        }
        if event.payload:
            line["payload"] = _plain(event.payload)
        if event.duration_ms is not None:
            line["duration_ms"] = event.duration_ms
        if event.cost_usd is not None:
            line["cost_usd"] = _plain(event.cost_usd)
        lines.append(line)
    return lines


def _read(store: Any, slug: str) -> _Stored:
    """The stored design in the file form, the batch the database gave for
    it, its archive, and what was left out. Reads only.

    The design is read with many statements, not in one transaction. The
    database's own revision of the design is taken before and after; when
    it has moved, what was read may be of two states and
    :class:`~precis_pcb.design_files.DesignError` is raised."""
    ref = store.get_ref(kind="pcb", id=slug)
    if ref is None:
        raise DesignError(f"no pcb {slug!r} in the database")
    ref_id = int(ref.id)
    before = store.pcb_design_revision(ref_id)
    batch, annotations = board_script.board_batch(store, slug)
    not_in_board = list(annotations.get("left_out") or [])
    batch, unbound = _bind_features(_plain(batch), store.pcb_features_list(ref_id))
    not_in_board += unbound
    # Part types and instances share a component row in the authored batch.
    load = store.pcb_load(ref_id, include_frames=True)
    instances = load.get("instances") or []
    bindings = {i["refdes"]: i["frame"] for i in instances if "frame" in i}
    for component in batch["components"]:
        if (binding := bindings.get(component["refdes"])) is not None:
            component["frame"] = binding
    authored, taken = _authored(batch)
    design = design_from_batch(slug, str(ref.title or slug), authored)
    trace_ref = ((authored.get("meta") or {}).get("generated") or {}).get("trace")
    if isinstance(trace_ref, dict):
        job = trace_ref.get("run_job")
        design.trace = frames.read_ws_trace(
            store, ref_id if job is None else int(job), trace_ref.get("root")
        )
    design.last_place = taken.get(_PLACE_SUMMARY)
    design.footprints = _footprints(store, slug, instances)
    wanted = {str(i["part_lcsc"]) for i in instances if i.get("part_lcsc")}
    if wanted:
        found = _plain(store.pcb_catalog_parts_for(ref_id))
        design.parts = {"parts": found, "missing": sorted(wanted - found.keys())}
    calls = store.pcb_generators_for(ref_id)
    if calls:
        features = store.pcb_features_list(ref_id)
        measures = store.pcb_measures_list(ref_id)
        design.generated = {
            name: _plain(
                {
                    **{key: call[key] for key in ("version", "refdes", "ledger")},
                    "features": [
                        {
                            k: v
                            for k, v in row.items()
                            if k != "feature_id" and v is not None
                        }
                        for row in features
                        if row.get("note") == f"generator:{name}"
                    ],
                    "measures": [
                        {
                            k: v
                            for k, v in row.items()
                            if k != "measure_id" and v is not None
                        }
                        for row in measures
                        if (row.get("meta") or {}).get("generator") == name
                    ],
                }
            )
            for name, call in sorted(calls.items())
        }

    board = _plain(load.get("board"))
    board_id = None if board is None else int(board["board_id"])
    if board is not None and board_id is not None:
        meta = board.get("meta") or {}
        design.phase = meta.get("phase")
        if board.get("fold_lines"):
            design.fold_lines = board["fold_lines"]
        if meta.get("jlc_order") is not None:
            design.order = {"jlc_order": meta["jlc_order"]}
        design.fixed_copper = _sorted(
            [_plain(row) for row in store.pcb_fixed_copper_list(board_id)]
        )
        design.board_meta = _board_meta(board, batch) or None
    # The board, placement and construction trace are final here.
    design.routes = _routes(store, ref_id, board_id, design.revision(), taken)
    if board is not None:
        design.checks = _checks(store, ref_id, board, design)

    snapshot = store.pcb_netlist_snapshot_latest(ref_id)
    if snapshot is not None:
        design.snapshots = [
            {
                "content_hash": snapshot["content_hash"],
                "pins": _plain(snapshot["pins"]),
                "prior": _plain(snapshot["prior"]),
                "meta": _plain(snapshot["meta"]),
                "at": _plain(snapshot["created_at"]),
            }
        ]
    design.notes = [
        {
            "name": note["name"],
            "kind": note["kind"],
            "body": note["body"],
            "re": note["re"],
            "about": list(note["about"] or []),
            "origin": note["origin"],
            "at": _plain(note["created_at"]),
        }
        for note in store.pcb_notes_list(ref_id)
    ]
    design.log = _log(store, ref_id)
    archive, left_out = _archive(store, ref)
    if store.pcb_design_revision(ref_id) != before:
        raise DesignError(f"{slug}: the design changed while it was read")
    return _Stored(design, batch, archive, left_out, not_in_board)


def export_design(store: Any, documents: DocumentStore, slug: str) -> Exported:
    """Write the stored design ``slug`` to ``documents``, replacing an
    earlier export of it and its archive. The database is read and not
    written.

    Nothing is written when the design changed while it was read, or
    unless the design survives the form: it goes through
    a store in memory and back (:func:`~precis_pcb.design_files.round_trip`:
    every document passes the schema, every part comes back as it went in),
    and what comes back must give, through :func:`stored_batch`, the batch
    the database gave. :class:`~precis_pcb.design_files.DesignError`
    otherwise.

    When no live design has that name and a retired one does, that one is
    written as :func:`export_retired` writes it."""
    ref = store.get_ref(kind="pcb", id=slug, include_deleted=True)
    if ref is not None and ref.retired_at is not None:
        return export_retired(store, documents, int(ref.id))
    stored = _read(store, slug)
    back = round_trip(stored.design)
    if not _same_batch(stored_batch(back), stored.batch):
        raise DesignError(
            f"{slug}: the documents do not give back the batch of the database"
        )
    revision = write_design(documents, stored.design, expect=ANY)
    write_archive(documents, slug, stored.archive, expect=ANY)
    return Exported(
        slug=slug,
        revision=revision,
        stale=tuple(back.stale()),
        left_out=tuple(stored.left_out),
        not_in_board=tuple(stored.not_in_board),
        generators_behind=tuple(
            generators.stale_generators(
                {
                    g["name"]: {
                        **g,
                        **(stored.design.generated or {}).get(g["name"], {}),
                    }
                    for g in stored.design.board.get("generators") or []
                }
            )
        ),
    )


def _retired_name(store: Any, ref: Any) -> str:
    """The name of a retired design in the files: its slug, or
    ``retired-<ref id>`` when it has none."""
    if ref.slug:
        return str(ref.slug)
    name = f"retired-{int(ref.id)}"
    other = store.get_ref(kind="pcb", id=name, include_deleted=True)
    if other is not None:
        raise DesignError(
            f"pcb {int(ref.id)} is retired and has no name; {name!r}, the name "
            f"it would get in the files, is the name of pcb {int(other.id)}"
        )
    return name


def export_retired(store: Any, documents: DocumentStore, ref_id: int) -> Exported:
    """Write the retired pcb design with the ref id ``ref_id`` to
    ``documents``: its archive, and no document of the form. The database
    is read and not written.

    Deleting a design retires its ref and, at the same time, the rows of
    the design that were live (``pcb_delete``). The readers of a design
    then give an empty one, so there is no ``board.json`` to write that
    would say what the design was. The archive has every row of it with
    the time it was retired, and that time is the ref's for the rows the
    delete retired.

    - The name in the files is the slug. A design made later under the
      same name takes the slug from the retired one; that one is written
      as ``retired-<ref id>``.
    - ``archive/`` is what :func:`export_design` writes there, and
      ``events.json``: the events of the design, each as a line of
      ``log.jsonl``, when there are any. The delete is among them:
      ``agent/deleted`` with the reason when one was given, else
      ``db/retired``, which the database records itself.
      ``archive/ref.json`` has the time the design was retired
      (``retired_at``).
    - An earlier export of the same design, from when it lived, loses its
      documents of the form: what is in the files is then no design
      (:func:`~precis_pcb.design_files.list_designs` does not list it).
      Other documents under the name stay.

    :class:`~precis_pcb.design_files.DesignError` when there is no such
    retired design, and when the files hold a design of that name that is
    not an export of this one; that design is left as it is."""
    ref = store.get_ref(kind="pcb", id=int(ref_id), include_deleted=True)
    if ref is None:
        raise DesignError(f"no pcb with the ref id {ref_id} in the database")
    if ref.retired_at is None:
        raise DesignError(f"pcb {ref_id} ({ref.slug}) is not retired")
    name = _retired_name(store, ref)
    archive, left_out = _archive(store, ref)
    events = _log(store, int(ref.id))
    if events:
        archive["events.json"] = {"events": events}

    prefix = name + "/"
    try:
        there = documents.read(prefix + ARCHIVE + "ref.json").json
    except DocumentMissing:
        there = None
    of = there.get("ref") if isinstance(there, dict) else None
    earlier = isinstance(of, dict) and of.get("id") == int(ref.id)
    if not earlier and documents.revision(prefix + BOARD) is not None:
        raise DesignError(
            f"{name}: the files hold a design of that name that is not an "
            f"export of pcb {int(ref.id)}, which is retired"
        )
    write_archive(documents, name, archive, expect=ANY)
    if earlier:
        remove_design(documents, name, expect=ANY)
    return Exported(slug=name, revision=None, stale=(), left_out=tuple(left_out))
