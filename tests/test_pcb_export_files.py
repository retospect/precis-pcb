"""``precis pcb export-files``: a stored design as design files, proven on
the test database.

The design the tests export has everything the form carries: fixed copper,
an authored plane and a derived one, router copper and a route sketch, the
two run summaries, an authored phase, two check runs (one the design has
moved on from, one current), a netlist snapshot, notes, and the record of
an order.

What is proven:

- the documents give back the batch the database gives, and each other
  document is what its store reader returns;
- the export changes nothing in the database, and the command's session
  cannot;
- a design that has not changed exports to the same documents;
- the exported batch, put into the database under another name and
  exported again, gives the same authored documents, and the two designs
  check alike;
- the export is a complete copy: every column of every ``pcb_`` table is in
  a document of the archive or named in ``NOT_EXPORTED``;
- a design that was deleted is exported as its archive, under its name or,
  when a later design took the name, under its ref id.
"""

from __future__ import annotations

import argparse
import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from precis.design import history
from precis.dispatch import Hub
from precis.errors import BadInput
from precis.store import Store
from precis.store.types import ChunkInsert
from precis_geom import trace_schema
from precis_pcb import check_run, export_files
from precis_pcb import local as pcb_local
from precis_pcb import rows as pcb_rows
from precis_pcb.board_script import board_batch
from precis_pcb.cli import pcb as pcb_cli
from precis_pcb.design_files import (
    Design,
    DesignError,
    content_hash,
    design_from_batch,
    list_designs,
    load_design,
    write_design,
)
from precis_pcb.docstore import DirectoryStore, MemoryStore, canonical_json
from precis_pcb.export_files import (
    NOT_EXPORTED,
    Exported,
    export_design,
    export_retired,
    retired_ids,
    stored_batch,
    stored_slugs,
)
from precis_pcb.handler import PcbHandler

from .test_pcb_declared_pins import _mini_design
from .test_pcb_frames_view import _traced_batch

pytestmark = pytest.mark.db

SLUG = "exp-full"


@pytest.fixture
def pcb(store: Any) -> PcbHandler:
    return PcbHandler(hub=Hub(store=store))


def _track(net_id: int, y: float) -> dict[str, Any]:
    return {
        "ctype": "track",
        "layer": "B.Cu",
        "net_id": net_id,
        "route_id": None,
        "geom": {
            "segments": [{"shape": "line", "start": [-5.0, y], "end": [5.0, y]}],
            "width_mm": 0.2,
        },
    }


def _full(pcb: PcbHandler, store: Any, slug: str = SLUG) -> int:
    """Store the design described in the module docstring; its ref id."""
    pcb.put(id=slug, args=_mini_design())
    ref = store.get_ref(kind="pcb", id=slug)
    board_id = store.pcb_ensure_board(ref.id)
    net_ids = store.pcb_net_ids(ref.id)
    assert store.pcb_assign_plane(ref.id, "F.Cu", "GND")
    store.pcb_fixed_copper_put(
        ref.id,
        board_id,
        "__epro_source",
        "epro_import",
        "1",
        [
            {
                "ctype": "track",
                "layer": "F.Cu",
                "net": "VDD",
                "geom": {
                    "segments": [
                        {"shape": "line", "start": [-7.0, 0.0], "end": [-7.0, -3.0]}
                    ],
                    "width_mm": 0.2,
                },
                "meta": {"source_sha256": "0f" * 32},
            }
        ],
    )
    # The first check run: the design moves on from it below.
    pcb.put(id=slug, args={"op": "check"})
    store.pcb_routes_write(
        ref.id,
        board_id,
        {"SIG": {"status": "realized", "layer_assign": ["B.Cu"], "meta": {"k": 1}}},
    )
    store.pcb_copper_replace(
        board_id, [_track(net_ids["SIG"], 9.0), _track(net_ids["SIG"], 8.0)]
    )
    store.pcb_planes_replace_derived(ref.id, board_id, {"VDD": "B.Cu"})
    store.pcb_last_route_merge(ref.id, {"realized": 1, "failed": 0, "digest": "d1"})
    store.pcb_set_board_phase(ref.id, "routed")
    store.pcb_netlist_snapshot_write(
        board_id,
        content_hash="h1",
        pins=[{"refdes": "U1", "pin": "SIG", "net": "SIG"}],
        prior=[["U1.SIG", "SIG"]],
        meta={"why": "test"},
    )
    store.pcb_note_insert(
        ref.id, name="q1", kind="question", body="Why B.Cu?\nTwo lines."
    )
    store.pcb_note_insert(
        ref.id,
        name="a1",
        kind="answer",
        body="F.Cu is the pour.",
        re="q1",
        about=["SIG"],
    )
    store.pcb_merge_board_meta(ref.id, {"jlc_order": {"batch": "B1"}})
    store.append_event(
        ref.id, source="job", event="route", payload={"realized": 1}, duration_ms=12
    )
    store.append_event(ref.id, source="user", event="phase")
    # The second check run: of the design as it now is.
    pcb.put(id=slug, args={"op": "check"})
    return int(ref.id)


def _state(store: Any, ref_id: int) -> tuple[Any, ...]:
    """What a write to the design would change."""
    ref = store.get_ref(kind="pcb", id=ref_id)
    return (
        store.pcb_design_revision(ref_id),
        canonical_json(export_files._plain(dict(ref.meta or {}))),
        len(store.events_for(ref_id, limit=10_000)),
        canonical_json(export_files._plain(store.pcb_load(ref_id)["board"])),
    )


def _living(names: list[str]) -> list[str]:
    """The documents of the form among ``names``: not those of an archive."""
    return [name for name in names if "/archive/" not in name]


def _archive(documents: Any, slug: str) -> dict[str, Any]:
    """The archive of a design, by the name below ``archive/``."""
    prefix = f"{slug}/archive/"
    return {
        name[len(prefix) :]: documents.read_json(name)
        for name in documents.names(prefix)
    }


def _ordered(batch: dict[str, Any]) -> str:
    planes = sorted(batch.get("planes") or [], key=canonical_json)
    return canonical_json({**batch, "planes": planes})


# --- the proof ----------------------------------------------------------------


def test_the_documents_give_back_what_the_database_holds(
    pcb: PcbHandler, store: Any, tmp_path: Path
) -> None:
    ref_id = _full(pcb, store)
    board_id = int(store.pcb_load(ref_id)["board"]["board_id"])
    before = _state(store, ref_id)
    documents = DirectoryStore(tmp_path / "designs", create=True)

    done = export_design(store, documents, SLUG)

    assert _state(store, ref_id) == before, "the export changed the database"
    runs = [r["run_id"] for r in store.pcb_drc_runs_list(board_id)]
    assert len(runs) == 2
    assert _living(documents.names()) == [
        f"{SLUG}/board.json",
        f"{SLUG}/checks/0001.json",
        f"{SLUG}/checks/0002.json",
        f"{SLUG}/head.json",
        f"{SLUG}/log.jsonl",
        f"{SLUG}/notes.jsonl",
        f"{SLUG}/order.json",
        f"{SLUG}/placement.json",
        f"{SLUG}/routes.json",
        f"{SLUG}/snapshots/0001.json",
    ]
    design = load_design(documents, SLUG)
    assert done.revision == design.revision()
    assert done.stale == (f"checks/{runs[0]}",) == tuple(design.stale())
    assert done.left_out == ()
    assert design.order == {"jlc_order": {"batch": "B1"}}
    assert design.fold_lines is None and design.board_meta is None

    # The batch: what `board_batch` gives, from the documents alone.
    stored = export_files._plain(board_batch(store, SLUG)[0])
    assert _ordered(stored_batch(design)) == _ordered(stored)
    # The authored document has nothing a run derived, and no pose.
    batch = design.board
    assert batch["planes"] == [{"layer": "F.Cu", "net": "GND"}]
    assert "last_route" not in (batch.get("meta") or {})
    assert not any(
        {"x", "y", "rot", "layer", "fixed"} & set(c) for c in batch["components"]
    )
    assert sorted(design.poses) == ["U1", "U2"]
    assert design.phase == "routed"

    # placement.json: the fixed copper, as its reader gives it.
    fixed = export_files._plain(store.pcb_fixed_copper_list(board_id))
    assert design.fixed_copper == fixed and len(fixed) == 1
    assert fixed[0]["fixed"] is True and fixed[0]["net"] == "VDD"

    # routes.json: the sketch of the one net the router touched, the
    # router's copper (not the fixed copper), the derived plane, the summary.
    routes = design.routes
    assert routes is not None and routes["for"] == design.revision()
    assert routes["routes"] == {
        "SIG": {**export_files._NO_ROUTE, "status": "realized",
                "layer_assign": ["B.Cu"], "meta": {"k": 1}}
    }  # fmt: skip
    listed = export_files._plain(store.pcb_copper_list(board_id))
    assert len(listed) == 3
    assert routes["copper"] == sorted(
        (row for row in listed if not row.get("fixed")), key=canonical_json
    )
    assert len(routes["copper"]) == 2
    assert routes["planes"] == [{"layer": "B.Cu", "net": "VDD", "source": "derived"}]
    assert routes["last_route"] == {"realized": 1, "failed": 0, "digest": "d1"}

    # checks: both runs, oldest first, each with the findings of its run.
    first, second = design.checks
    assert [first["run"], second["run"]] == runs
    for check in design.checks:
        assert check["findings"] == export_files._plain(
            store.pcb_drc_findings_for_run(board_id, check["run"])
        )
        assert check["findings"], "the mini design has findings"
    assert first["for"] is None and first["routes"] is None
    assert second["for"] == design.revision()
    assert second["routes"] == content_hash(design.routes_document())
    assert second["pads_only"] is False and second["scope"] == "full"
    assert store.pcb_drc_run_freshness(ref_id, runs[1])["stale"] is False
    assert store.pcb_drc_run_freshness(ref_id, runs[0])["stale"] is True

    # snapshots, notes, log.
    assert design.snapshots == [
        {
            "content_hash": "h1",
            "pins": [{"refdes": "U1", "pin": "SIG", "net": "SIG"}],
            "prior": [["U1.SIG", "SIG"]],
            "meta": {"why": "test"},
            "at": store.pcb_netlist_snapshot_latest(ref_id)["created_at"].isoformat(),
        }
    ]
    assert [(n["name"], n["kind"], n["re"], n["about"]) for n in design.notes] == [
        ("q1", "question", None, []),
        ("a1", "answer", "q1", ["SIG"]),
    ]
    assert design.notes[0]["body"] == "Why B.Cu?\nTwo lines."
    events = list(reversed(store.events_for(ref_id, limit=10_000)))
    assert [line["op"] for line in design.log] == [str(e.event) for e in events]
    assert [(line["op"], line["source"]) for line in design.log] == [
        ("route", "job"),
        ("phase", "user"),
    ]
    assert design.log[0]["payload"] == {"realized": 1}
    assert design.log[0]["duration_ms"] == 12
    assert set(design.log[1]) == {"op", "source", "at"}
    assert design.log[0]["at"] == events[0].ts.isoformat()


def test_a_design_that_has_not_changed_exports_to_the_same_documents(
    pcb: PcbHandler, store: Any
) -> None:
    _full(pcb, store)
    one, two = MemoryStore(), MemoryStore()
    assert export_design(store, one, SLUG) == export_design(store, two, SLUG)
    assert one.names() == two.names()
    assert [one.revision(n) for n in one.names()] == [
        two.revision(n) for n in two.names()
    ]


def test_an_export_replaces_the_earlier_one_and_keeps_other_files(
    pcb: PcbHandler, store: Any, tmp_path: Path
) -> None:
    ref_id = _full(pcb, store)
    root = tmp_path / "designs"
    documents = DirectoryStore(root, create=True)
    first = export_design(store, documents, SLUG)
    (root / SLUG / "out").mkdir()
    (root / SLUG / "out" / "gerbers.zip").write_bytes(b"zip")
    (root / SLUG / "README.md").write_text("mine\n")

    # The router's work is withdrawn: no copper, no sketch, no plane, no summary.
    board_id = int(store.pcb_load(ref_id)["board"]["board_id"])
    store.pcb_copper_replace(board_id, [])
    store.pcb_routes_write(ref_id, board_id, {"SIG": {"status": "unrouted"}})
    store.pcb_planes_replace_derived(ref_id, board_id, {})
    with store.tx() as conn:
        conn.execute(
            "UPDATE refs SET meta = meta - 'last_route' WHERE ref_id = %s", (ref_id,)
        )
    assert f"{SLUG}/archive/rows/pcb_copper.json" in documents.names()
    second = export_design(store, documents, SLUG)

    assert second.revision == first.revision, "routes are not part of the revision"
    names = documents.names(SLUG + "/")
    assert f"{SLUG}/routes.json" not in names
    assert f"{SLUG}/archive/rows/pcb_copper.json" not in names
    assert f"{SLUG}/out/gerbers.zip" in names
    # A file with a capital in its name is not a document; it is left alone.
    assert f"{SLUG}/README.md" not in names
    assert (root / SLUG / "README.md").read_text() == "mine\n"
    design = load_design(documents, SLUG)
    assert design.routes is None
    # Both runs are of a state the database has moved on from.
    assert [check["for"] for check in design.checks] == [None, None]
    assert len(second.stale) == 2


def test_a_design_with_only_its_authored_rows(pcb: PcbHandler, store: Any) -> None:
    pcb.put(id="exp-bare", args=_mini_design())
    documents = MemoryStore()
    done = export_design(store, documents, "exp-bare")
    assert _living(documents.names()) == [
        "exp-bare/board.json",
        "exp-bare/head.json",
        "exp-bare/placement.json",
    ]
    assert done.stale == () and done.left_out == ()
    # The archive: the ref and a document per table the design has a row in.
    assert sorted(_archive(documents, "exp-bare")) == [
        "ref.json",
        "rows/pcb_boards.json",
        "rows/pcb_components.json",
        "rows/pcb_features.json",
        "rows/pcb_instances.json",
        "rows/pcb_local_footprints.json",
        "rows/pcb_netconns.json",
        "rows/pcb_nets.json",
        "rows/pcb_pins.json",
    ]
    design = load_design(documents, "exp-bare")
    assert design.phase is None and design.routes is None and design.checks == []
    stored = export_files._plain(board_batch(store, "exp-bare")[0])
    assert _ordered(stored_batch(design)) == _ordered(stored)


def test_export_carries_the_instance_or_component_maker(
    pcb: PcbHandler, store: Any
) -> None:
    batch = _mini_design()
    for part in batch["components"]:
        part["frame"] = 4
    pcb.put(id=SLUG, args=batch)
    ref = store.get_ref(kind="pcb", id=SLUG)
    with store.pool.connection() as conn:
        conn.execute(
            "UPDATE pcb_instances SET meta = CASE WHEN refdes = 'U1' "
            "THEN jsonb_set(meta, '{frame}', '0') ELSE meta - 'frame' END WHERE ref_id = %s",
            (ref.id,),
        )
    documents = MemoryStore()
    export_design(store, documents, SLUG)
    parts = load_design(documents, SLUG).board["components"]
    assert {p["refdes"]: p["frame"] for p in parts} == {"U1": 0, "U2": 4}


@pytest.mark.parametrize("on_job", [False, True], ids=["design-record", "job-record"])
def test_export_selects_the_latest_matching_trace(pcb, store, tmp_path, on_job):
    trace, batch, _ = _traced_batch(tmp_path)
    job = (
        store.insert_ref(kind="job", slug=None, title="Script run", meta={})
        if on_job
        else None
    )
    pcb.put(id=SLUG, args={**batch, "trace": trace, "run_job": job.id if job else None})
    ref = store.get_ref(kind="pcb", id=SLUG)
    binding = ref.meta["generated"]["trace"]
    home = job.id if job else ref.id
    latest = {**trace, "run": {**trace["run"], "workspace": "latest"}}
    store.chunks.insert_chunks(
        home,
        [
            ChunkInsert(
                ord=1, text=trace_schema.dumps(latest), meta={"chunk_kind": "ws_trace"}
            ),
            ChunkInsert(
                ord=2,
                text=trace_schema.dumps({"schema": 3, "frames": []}),
                meta={"chunk_kind": "ws_trace"},
            ),
        ],
    )
    documents = MemoryStore()
    export_design(store, documents, SLUG)
    design = load_design(documents, SLUG)
    assert design.trace == latest
    assert design.board["meta"]["generated"]["trace"] == binding
    assert design.board["nets"][0]["meta"]["frame"] == batch["nets"][0]["frame"]

    missing = {**binding, "root": "unknown"}
    pcb.put(id=SLUG, args={**batch, "meta": {"generated": {"trace": missing}}})
    export_design(store, documents, SLUG)
    design = load_design(documents, SLUG)
    assert design.board["meta"]["generated"]["trace"] == missing
    assert design.trace is None and f"{SLUG}/trace.json" not in documents.names()


def test_a_design_whose_name_is_not_a_document_name_is_refused(
    pcb: PcbHandler, store: Any
) -> None:
    """A document name has no capital. The database has no such rule for
    the name of a design, so the export says which design it cannot write
    and why, and writes nothing of it."""
    pcb.put(id="Exp-Caps", args=_mini_design())
    assert store.get_ref(kind="pcb", id="Exp-Caps").slug == "Exp-Caps"
    documents = MemoryStore()
    with pytest.raises(
        DesignError, match=r"not a design name: 'Exp-Caps': .* lower-case letter"
    ):
        export_design(store, documents, "Exp-Caps")
    assert documents.names() == []


def test_nothing_is_written_for_a_design_that_does_not_come_back(
    pcb: PcbHandler, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _full(pcb, store)
    documents = MemoryStore()
    with pytest.raises(DesignError, match="no pcb 'exp-none' in the database"):
        export_design(store, documents, "exp-none")

    def _other(design: Design) -> dict[str, Any]:
        return {**design.batch(), "nets": []}

    monkeypatch.setattr(export_files, "stored_batch", _other)
    with pytest.raises(DesignError, match="do not give back the batch"):
        export_design(store, documents, SLUG)
    assert documents.names() == []


def test_a_design_that_changes_while_it_is_read_is_not_written(
    pcb: PcbHandler, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref_id = _full(pcb, store)
    notes = store.pcb_notes_list

    def _notes_after_an_edit(ref: int) -> list[dict[str, Any]]:
        store.pcb_set_board_phase(ref_id, "fab")
        return notes(ref)

    monkeypatch.setattr(store, "pcb_notes_list", _notes_after_an_edit)
    documents = MemoryStore()
    with pytest.raises(DesignError, match="changed while it was read"):
        export_design(store, documents, SLUG)
    assert documents.names() == []


def test_a_run_from_before_runs_had_a_row_is_exported(
    pcb: PcbHandler, store: Any
) -> None:
    """Before migration 0191 a run left findings and no row in
    ``pcb_drc_runs``. Such a run is listed, with the counts of its findings
    and ``pads_only`` unknown, and exported as stale."""
    ref_id = _full(pcb, store)
    board_id = int(store.pcb_load(ref_id)["board"]["board_id"])
    listed = store.pcb_drc_runs_list(board_id)
    old = listed[0]
    with store.tx() as conn:
        gone = conn.execute(
            "DELETE FROM pcb_drc_runs WHERE board_id = %s AND run_id = %s",
            (board_id, old["run_id"]),
        )
        assert gone.rowcount == 1

    again = store.pcb_drc_runs_list(board_id)
    assert [run["run_id"] for run in again] == [run["run_id"] for run in listed]
    assert again[1] == listed[1]
    assert again[0]["pads_only"] is None
    assert (again[0]["n_error"], again[0]["n_warn"]) == (old["n_error"], old["n_warn"])
    assert old["n_error"] + old["n_warn"] > 0

    documents = MemoryStore()
    export_design(store, documents, SLUG)
    first = load_design(documents, SLUG).checks[0]
    assert first["run"] == old["run_id"] and first["for"] is None
    assert first["pads_only"] is None
    assert len(first["findings"]) == old["n_error"] + old["n_warn"]


# --- through the database and back ----------------------------------------------


def _findings(store: Any, slug: str) -> list[tuple[str, str, str]]:
    ref = store.get_ref(kind="pcb", id=slug)
    ran = check_run.run(store, ref.id, store.pcb_load(ref.id), erc=True)
    assert ran is not None
    return sorted(
        (str(f["rule"]), str(f["severity"]), canonical_json(f.get("objects") or []))
        for f in (finding.to_row() for finding in ran.findings)
    )


def test_the_exported_batch_put_back_gives_the_same_design(
    pcb: PcbHandler, store: Any, tmp_path: Path
) -> None:
    """Files to database to files: the batch of the documents, put under
    another name, exports to the same authored batch and the same poses,
    and the two designs check alike."""
    _full(pcb, store)
    documents = DirectoryStore(tmp_path / "designs", create=True)
    export_design(store, documents, SLUG)
    original = load_design(documents, SLUG)

    assert original.board["planes"], "the batch carries a plane assignment"
    assert original.fixed_copper, "and the design has fixed copper"
    pcb.put(id="exp-copy", args=original.batch())
    copied = store.get_ref(kind="pcb", id="exp-copy")
    written = store.pcb_fixed_copper_restore(
        copied.id, store.pcb_ensure_board(copied.id), original.fixed_copper
    )
    assert written == len(original.fixed_copper)
    export_design(store, documents, "exp-copy")
    copy = load_design(documents, "exp-copy")

    assert list_designs(documents) == ["exp-copy", SLUG]
    assert copy.poses == original.poses
    assert canonical_json(copy.board) == canonical_json(original.board)
    assert _without_id(copy.fixed_copper) == _without_id(original.fixed_copper)
    # The copy was neither routed nor checked, and nobody claimed a phase.
    assert copy.routes is None and copy.checks == [] and copy.phase is None
    # The router's work is not in the batch, so the copy has none. Without
    # it the two are the same board to the checker.
    ref = store.get_ref(kind="pcb", id=SLUG)
    board_id = int(store.pcb_load(ref.id)["board"]["board_id"])
    store.pcb_copper_replace(board_id, [])
    store.pcb_routes_write(ref.id, board_id, {"SIG": {"status": "unrouted"}})
    store.pcb_planes_replace_derived(ref.id, board_id, {})
    store.pcb_set_board_phase(ref.id, None)
    found = _findings(store, SLUG)
    assert found, "the mini design has findings to compare"
    assert _findings(store, "exp-copy") == found


#: The tables a put of a batch writes. The others hold the work of the
#: router, of the checks and of a generator's copper, and the notes: a batch
#: has none of them.
_PUT_TABLES = (
    "pcb_boards",
    "pcb_components",
    "pcb_pins",
    "pcb_instances",
    "pcb_nets",
    "pcb_netconns",
    "pcb_features",
    "pcb_measures",
    "pcb_local_footprints",
    "pcb_net_classes",
    "pcb_roles",
    "pcb_planes",
    "pcb_generators",
)

#: What of a row says nothing of the design: the number the database gave
#: the row, the design and the board it is of, and its times.
_NO_FACT = frozenset(
    {
        "ref_id",
        "board_id",
        "class_id",
        "feature_id",
        "measure_id",
        "netconn_id",
        "plane_id",
        "role_id",
        "created_at",
        "updated_at",
        "retired_at",
    }
)

#: What the batch of a stored design does not carry of the rows a put
#: writes, each with the reason: a column, or a key of a ``meta``. The
#: archive has every one.
_NOT_IN_A_BATCH = {
    "pcb_instances.room_id": "it names a feature by its database id, and a "
    "feature has no name in a batch; no engine reads it",
    "pcb_components.courtyard": "a snapshot on the component that no engine "
    "reads: the courtyard comes from the footprint",
    "pcb_components.centroid": "as the courtyard",
}


#: The live rows the batch of a stored design does not carry, by table:
#: what tells such a row from the others, and the reason. The archive has
#: every one, and the export names them under the design.
_ROWS_NOT_IN_A_BATCH = {
    "pcb_features": (
        lambda row: row["ftype"] == "plane_net",
        "a plane_net feature is filed as a row of pcb_planes; a row of "
        "pcb_features with that type is from before a put did so, has no "
        "column for the net, pours nothing, is read by no engine, and a put "
        "refuses a plane_net feature that names no net",
    ),
}


def _not_in_a_batch(table: str, row: dict[str, Any]) -> bool:
    return table in _ROWS_NOT_IN_A_BATCH and _ROWS_NOT_IN_A_BATCH[table][0](row)


def _named_rows(archived: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """The live rows of the tables a put writes, each as canonical JSON
    without what says nothing of the design, and with a part, a net and a
    pin by its name where the row has the number of one. Without the rows
    ``_ROWS_NOT_IN_A_BATCH`` names."""
    part = {row["component_id"]: row["refdes"] for row in archived["pcb_instances"]}
    names = {
        "component_id": part,
        "instance_id": {
            row["instance_id"]: row["refdes"] for row in archived["pcb_instances"]
        },
        "net_id": {row["net_id"]: row["name"] for row in archived["pcb_nets"]},
        "pin_id": {
            row["pin_id"]: f"{part[row['component_id']]}.{row['name']}"
            for row in archived["pcb_pins"]
        },
    }
    out = {}
    for table in _PUT_TABLES:
        rows = []
        for row in archived[table]:
            if row.get("retired_at") is not None or _not_in_a_batch(table, row):
                continue
            plain = {
                column: names[column][value] if column in names else value
                for column, value in row.items()
                if column not in _NO_FACT and f"{table}.{column}" not in _NOT_IN_A_BATCH
            }
            if isinstance(plain.get("meta"), dict):
                plain["meta"] = {
                    key: value
                    for key, value in plain["meta"].items()
                    if f"{table}.meta.{key}" not in _NOT_IN_A_BATCH
                }
            rows.append(canonical_json(plain))
        out[table] = sorted(rows)
    return out


def _left_out(rows: dict[str, list[dict[str, Any]]], name: str) -> list[Any]:
    """The values the rows hold where ``name`` of ``_NOT_IN_A_BATCH`` says."""
    table, _, column = name.partition(".")
    if column.startswith("meta."):
        key = column.removeprefix("meta.")
        return [row["meta"][key] for row in rows[table] if key in row["meta"]]
    return [row[column] for row in rows[table] if row[column] is not None]


def _every_fact_batch():
    batch = _mini_design()
    batch["footprints"][0] = {**batch["footprints"][0], "note": "from the drawing"}
    first, second = batch["components"]
    first.update(polarized=True, max_travel_mm=2.0, note="the driver", frame="f1")
    second.update(
        polarized=False,
        supply={"mode": "consign", "mpn": "MINI-8Q"},
        courtyard=[[-4.0, -1.0], [5.0, -1.0], [5.0, 1.0], [-4.0, 1.0]],
        centroid=[0.5, 0.0],
    )
    batch["roles"] = [
        {"name": "drv", "voltage_v": 300, "fanout": 4},
        {"name": "bus", "voltage_v": None, "fanout": None},
        {"name": "one", "voltage_v": 5},
    ]
    batch["net_classes"] = {"power": {"clearance_mm": 0.5}}
    batch["nets"][1] = {
        "name": "VDD",
        "class": "power",
        "current": 0.5,
        "note": "the rail",
    }
    batch["features"].append({"ftype": "room", "x": 0.0, "y": 0.0, "geom": {}})
    batch["measures"] = [
        {
            "metric": "separation",
            "goal": 10.0,
            "strength": "soft",
            "operands": [{"refdes": "U1"}, {"refdes": "U2"}],
            "reason": "keep the two apart",
        }
    ]
    return batch


def _with_every_fact(pcb: PcbHandler, store: Any, slug: str) -> int:
    """A design with what a put stores of a part, a net, a role and a
    footprint, and what the operations write on a part afterwards."""
    batch = _every_fact_batch()
    pcb.put(id=slug, args=batch)
    ref = store.get_ref(kind="pcb", id=slug)
    room = next(f for f in store.pcb_features_list(ref.id) if f["ftype"] == "room")
    for args in (
        {"op": "pad", "refdes": "U1", "pad": "2", "dx": 0.1, "w": 0.5},
        {"op": "pad", "refdes": "U1", "hole": "add", "x": 0.5, "y": 2.0, "drill": 1.0},
        {
            "op": "move",
            "refdes": "U1",
            "label_spot": "top-right",
            "fixed_side": True,
            "group_fixed": True,
            "room_id": room["feature_id"],
        },
    ):
        pcb.put(id=slug, args=args)
    assert store.pcb_assign_plane(ref.id, "F.Cu", "GND")
    # A row as designs of the first installation have it: a plane feature
    # filed as a feature, from before a put filed it as a row of pcb_planes.
    with store.tx() as conn:
        conn.execute(
            "INSERT INTO pcb_features (ref_id, board_id, ftype, layer) "
            "SELECT ref_id, board_id, 'plane_net', 'In1.Cu' FROM pcb_boards "
            "WHERE ref_id = %s AND name = 'main'",
            (ref.id,),
        )
    return int(ref.id)


def test_a_design_put_back_from_its_export_has_the_same_rows(
    pcb: PcbHandler, store: Any
) -> None:
    """The acceptance test of the form. The batch of the documents, put
    under another name, gives the rows the design has: table by table and
    column by column, without the numbers and the times, and with nothing
    left out but what ``_NOT_IN_A_BATCH`` names with its reason.

    The test above cannot see a fact the batch drops, because both of its
    sides are batches. This one compares the rows, so a column or a key of
    a ``meta`` that a put or an operation writes and the batch does not
    carry fails here."""
    ref_id = _with_every_fact(pcb, store, "exp-facts")
    documents = MemoryStore()
    done = export_design(store, documents, "exp-facts")
    assert done.not_in_board == ("1 plane_net feature(s) that name no net (In1.Cu)",)
    original = load_design(documents, "exp-facts")
    assert [f["ftype"] for f in original.board["features"]] == ["outline", "room"]

    part = {str(c["refdes"]): c for c in original.board["components"]}
    assert part["U1"]["polarized"] is True and part["U2"]["polarized"] is False
    assert part["U2"]["supply"] == {"mode": "consign", "mpn": "MINI-8Q"}
    assert part["U1"]["pad_overrides"] == {
        "2": {"dx": 0.1, "w": 0.5},
        "#holes": {"add": [{"x": 0.5, "y": 2.0, "dia_mm": 1.0}]},
    }
    assert part["U1"]["label_spot"] == "top-right"
    assert part["U1"]["fixed_side"] is True and part["U1"]["group_fixed"] is True
    assert not {"pad_overrides", "label_spot", "fixed_side"} & part["U2"].keys()
    assert original.board["roles"] == {
        "bus": {"name": "bus", "fanout": None},
        "drv": {"name": "drv", "voltage": 300.0, "fanout": 4},
        "one": {"name": "one", "voltage": 5.0},
    }
    assert original.board["footprints"][0]["note"] == "from the drawing"

    pcb.put(id="exp-facts-copy", args=original.batch())

    copied = store.get_ref(kind="pcb", id="exp-facts-copy")
    theirs = store.pcb_archive_rows(ref_id)
    ours = store.pcb_archive_rows(copied.id)
    # What the batch leaves out is in the design and in its archive, and
    # not in the copy: each exception is one.
    archive = _archive(documents, "exp-facts")
    # A table with no row of the design has no document.
    archived = {
        table: archive.get(f"rows/{table}.json", {"rows": []})["rows"]
        for table in _PUT_TABLES
    }
    for name in _NOT_IN_A_BATCH:
        assert _left_out(theirs, name), f"the design has no {name}"
        assert _left_out(archived, name) == _left_out(theirs, name)
        assert _left_out(ours, name) == [], name
    for table in _ROWS_NOT_IN_A_BATCH:
        rows = [r for r in theirs[table] if _not_in_a_batch(table, r)]
        assert rows, f"the design has no such row of {table}"
        assert [r for r in archived[table] if _not_in_a_batch(table, r)] == (
            export_files._plain(rows)
        )
        assert not [r for r in ours[table] if _not_in_a_batch(table, r)], table
    expected, got = _named_rows(theirs), _named_rows(ours)
    for table in _PUT_TABLES:
        assert got[table] == expected[table], table
    # The generators are in the test below.
    assert [t for t in _PUT_TABLES if not expected[t]] == ["pcb_generators"]

    # The engines that run on the batch read the same facts as the ones
    # that run on the database.
    graph = {str(i["refdes"]): i for i in store.pcb_graph(ref_id)["instances"]}
    load = {str(i["refdes"]): i for i in store.pcb_load(ref_id)["instances"]}
    for row in pcb_local.batch_to_graph(original.batch())["instances"]:
        refdes = str(row["refdes"])
        for key in ("pad_overrides", "polarized", "fixed_side", "group_fixed"):
            assert row.get(key) == graph[refdes].get(key), (refdes, key)
        for key in ("label_spot", "supply"):
            assert row.get(key) == load[refdes].get(key), (refdes, key)


def test_the_exported_batch_put_again_names_nothing_of_a_part_as_ignored(
    handler, design
) -> None:
    """A put on a part that is there keeps what the part has. The batch of
    the documents gives what the design has, so the reply names nothing as
    ignored and no row changes; a fact of a part that differs is named with
    the operation that writes it."""
    slug = "exp-again"
    handler.put(id=slug, args=_every_fact_batch())
    handler.put(
        id=slug, args={"op": "pad", "refdes": "U1", "pad": "2", "dx": 0.1, "w": 0.5}
    )
    handler.put(
        id=slug,
        args={
            "op": "pad",
            "refdes": "U1",
            "hole": "add",
            "x": 0.5,
            "y": 2.0,
            "drill": 1.0,
        },
    )
    handler.put(
        id=slug,
        args={
            "op": "move",
            "refdes": "U1",
            "label_spot": "top-right",
            "fixed_side": True,
            "group_fixed": True,
        },
    )
    handler.put(id=slug, args={"op": "plane_net", "layer": "F.Cu", "net": "GND"})
    batch = design(slug).batch()
    # A feature and a measure have no key, and a put inserts each one it is
    # given: a batch that is put again goes without them.
    del batch["features"], batch["measures"]
    before = design(slug).batch()

    reply = handler.put(id=slug, args=batch)

    assert "ignored on re-put" not in reply.body
    assert design(slug).batch() == before

    first = next(c for c in batch["components"] if c["refdes"] == "U1")
    first.update(pad_overrides={"2": {"dx": 0.3}}, label_spot="left", fixed_side=False)
    reply = handler.put(id=slug, args=batch)

    block = reply.body.split("## ignored on re-put", 1)[1]
    line = next(l for l in block.splitlines() if l.startswith("- U1:"))
    assert "pad_overrides" in line and "op='pad'" in line
    assert "label_spot" in line and "fixed_side" in line and "op='move'" in line
    assert "group_fixed" not in line
    assert design(slug).batch() == before


def test_a_put_judges_what_the_operations_would_have_judged(handler, host) -> None:
    """A batch may carry for a new part what ``op='move'`` and ``op='pad'``
    write. A put judges each by its shape and stores nothing of a batch it
    refuses."""
    for key, value, message in (
        ("fixed_side", "yes", "'fixed_side' is a boolean flag"),
        ("group_fixed", 1, "'group_fixed' is a boolean flag"),
        ("label_spot", "middle", "label_spot must be one of"),
        ("pad_overrides", [], "pad_overrides must be an object"),
        ("pad_overrides", {"2": {"dz": 1.0}}, "pad '2' has unknown keys"),
        ("pad_overrides", {"2": {"w": 0}}, "w must be a number of mm above zero"),
        ("pad_overrides", {"#silk": {"add": []}}, "entry '#silk'"),
    ):
        batch = _mini_design()
        batch["components"][0][key] = value
        with pytest.raises(BadInput, match=message):
            handler.put(id="exp-refused", args=batch)
        assert host.documents().thing("exp-refused") is None

    batch = _mini_design()
    batch["roles"] = {"drv": {"name": "other", "voltage": 300}}
    with pytest.raises(BadInput, match="its name is given as 'other' too"):
        handler.put(id="exp-refused", args=batch)
    batch["roles"] = {"drv": {"voltage": 300, "voltage_v": 5}}
    with pytest.raises(BadInput, match="two voltages"):
        handler.put(id="exp-refused", args=batch)


def test_a_design_with_a_generator_put_back_is_the_same_design(
    pcb: PcbHandler, store: Any
) -> None:
    """What a generator emitted is in the batch once: the recipe, and of
    its output what a put takes by its key. Its features and measures have
    no key, so the batch leaves them to the recipe. Put back, the design
    has each of them once."""
    recipe = {
        "generators": [
            {"name": "ARR1", "generator": "ewod_pad_array", "params": {"grid": [3, 3]}}
        ]
    }
    pcb.put(id="exp-gen", args=recipe)
    made = store.get_ref(kind="pcb", id="exp-gen")
    features = store.pcb_features_list(made.id)
    measures = store.pcb_measures_list(made.id)
    assert features and measures, "the generator emits both"
    documents = MemoryStore()
    export_design(store, documents, "exp-gen")
    original = load_design(documents, "exp-gen")
    assert [g["name"] for g in original.board["generators"]] == ["ARR1"]
    assert "features" not in original.board and "measures" not in original.board
    assert original.fixed_copper, "and fixed copper"

    pcb.put(id="exp-gen-copy", args=original.batch())

    copied = store.get_ref(kind="pcb", id="exp-gen-copy")
    assert len(store.pcb_features_list(copied.id)) == len(features)
    assert len(store.pcb_measures_list(copied.id)) == len(measures)
    export_design(store, documents, "exp-gen-copy")
    copy = load_design(documents, "exp-gen-copy")
    assert canonical_json(copy.board) == canonical_json(original.board)
    assert copy.poses == original.poses
    assert _without_id(copy.fixed_copper) == _without_id(original.fixed_copper)
    expected = _named_rows(store.pcb_archive_rows(made.id))
    got = _named_rows(store.pcb_archive_rows(copied.id))
    assert expected["pcb_generators"] and expected["pcb_measures"]
    for table in _PUT_TABLES:
        assert got[table] == expected[table], table


# --- a complete copy ------------------------------------------------------------


def test_fold_lines_and_the_rest_of_the_board_row_are_of_the_board(
    pcb: PcbHandler, store: Any
) -> None:
    """Fold lines are of the board and of its revision, and so is every key
    of the board row's meta that is exported as nothing else: the checker
    and the engines read them."""
    ref_id = _full(pcb, store)
    flat = export_design(store, MemoryStore(), SLUG)
    lines = [{"axis": "y", "at": 0.0, "angle_deg": 90}]
    with store.tx() as conn:
        conn.execute(
            "UPDATE pcb_boards SET fold_lines = %s WHERE ref_id = %s",
            (Jsonb(lines), ref_id),
        )
    store.pcb_merge_board_meta(ref_id, {"process": "flex-2l"})
    documents = MemoryStore()

    done = export_design(store, documents, SLUG)

    design = load_design(documents, SLUG)
    assert design.fold_lines == lines
    assert documents.read_json(f"{SLUG}/board.json")["fold_lines"] == lines
    assert done.revision == design.revision() != flat.revision
    assert done.left_out == ()
    assert design.board_meta == {"process": "flex-2l"}
    assert documents.read_json(f"{SLUG}/board.json")["board_meta"] == {
        "process": "flex-2l"
    }
    board = _archive(documents, SLUG)["rows/pcb_boards.json"]["rows"][0]
    assert board["meta"]["process"] == "flex-2l" and board["fold_lines"] == lines
    # What is exported as something else is not there a second time.
    assert set(board["meta"]) > {"process"}
    assert not set(design.board_meta) & export_files._BOARD_META_CARRIED

    store.pcb_merge_board_meta(ref_id, {"process": "rigid-4l"})
    again = export_design(store, documents, SLUG)
    assert again.revision != done.revision


def test_the_archive_holds_what_the_form_gives_no_place(
    pcb: PcbHandler, store: Any
) -> None:
    """Netlist snapshots before the latest, the note beside a route status,
    retired rows and the history of the design."""
    ref_id = _full(pcb, store)
    board_id = store.pcb_ensure_board(ref_id)
    store.pcb_netlist_snapshot_write(
        board_id, content_hash="h2", pins=[], prior=[], meta={}
    )
    store.pcb_routes_write(
        ref_id,
        board_id,
        {"SIG": {"status": "realized", "layer_assign": ["B.Cu"], "note": "by hand"}},
    )
    assert store.pcb_note_retire(ref_id, "a1")
    assert store.pcb_fixed_copper_retire(ref_id, "__epro_source") == 1
    checkpoint = history.save_checkpoint(
        store, ref_id, label="pcb-chat-1", payload={"poses": 2}, envelope_revision=1
    )
    history.record_revision(
        store,
        ref_id,
        rev=1,
        ops=[{"op": "move", "refdes": "U1", "dx": 1.0}],
        turn="conv~3",
        checkpoint_id=checkpoint.id,
    )
    history.record_branch(store, ref_id, reason="try a wider board")
    documents = MemoryStore()

    done = export_design(store, documents, SLUG)

    design = load_design(documents, SLUG)
    archive = _archive(documents, SLUG)
    assert done.left_out == ()
    assert all(document["form"] == 1 for document in archive.values())
    # The form has the latest snapshot; the archive has both.
    assert [s["content_hash"] for s in design.snapshots] == ["h2"]
    assert [
        row["content_hash"]
        for row in archive["rows/pcb_netlist_snapshots.json"]["rows"]
    ] == ["h1", "h2"]
    # The note beside the status of a route.
    (route,) = archive["rows/pcb_routes.json"]["rows"]
    assert (route["status"], route["note"]) == ("realized", "by hand")
    # Retired rows: gone from the form, kept here with the time they went.
    assert [note["name"] for note in design.notes] == ["q1"]
    notes = archive["rows/pcb_notes.json"]["rows"]
    assert [(n["name"], n["retired_at"] is None) for n in notes] == [
        ("q1", True),
        ("a1", False),
    ]
    assert design.fixed_copper == []
    (fixed,) = archive["rows/pcb_fixed_copper.json"]["rows"]
    assert fixed["retired_at"] is not None and fixed["generator"] == "epro_import"
    # The history precis kept for the design.
    past = archive["history.json"]
    assert past["revisions"] == [
        {
            "rev": 1,
            "ops": [{"op": "move", "refdes": "U1", "dx": 1.0}],
            "turn": "conv~3",
            "checkpoint_id": checkpoint.id,
            "created_at": past["revisions"][0]["created_at"],
        }
    ]
    (kept,) = past["checkpoints"]
    assert (kept["label"], kept["payload"]) == ("pcb-chat-1", {"poses": 2})
    assert past["branch"]["reason"] == "try a wider board"
    assert past["branches"] == [] and past["envelope_revisions"] == []
    # The ref the archived rows name.
    ref = archive["ref.json"]["ref"]
    assert (ref["id"], ref["kind"], ref["slug"]) == (ref_id, "pcb", SLUG)
    assert {row["ref_id"] for row in notes} == {ref_id}
    # Neither read with the design nor of its revision.
    assert done.revision == design.revision()
    # A design without history has no such document.
    pcb.put(id="exp-bare", args=_mini_design())
    bare = MemoryStore()
    export_design(store, bare, "exp-bare")
    assert "history.json" not in _archive(bare, "exp-bare")


# --- retired designs -------------------------------------------------------------


def _at(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text)


def test_a_retired_design_is_exported_as_its_archive_alone(
    pcb: PcbHandler, store: Any
) -> None:
    ref_id = _full(pcb, store)
    history.record_branch(store, ref_id, reason="try a wider board")
    pcb.delete(id=SLUG, reason="superseded by exp-next")
    assert stored_slugs(store) == [] and retired_ids(store) == [ref_id]
    # What the readers of a design give for it now: nothing to write.
    assert store.pcb_load(ref_id)["instances"] == []
    with pytest.raises(DesignError, match="no pcb 'exp-none' in the database"):
        export_design(store, MemoryStore(), "exp-none")
    documents = MemoryStore()

    done = export_retired(store, documents, ref_id)

    assert done == Exported(slug=SLUG, revision=None, stale=(), left_out=())
    assert list_designs(documents) == [] and _living(documents.names()) == []
    with pytest.raises(DesignError, match="no design"):
        load_design(documents, SLUG)
    archive = _archive(documents, SLUG)
    assert all(document["form"] == 1 for document in archive.values())
    ref = archive["ref.json"]["ref"]
    assert (ref["id"], ref["kind"], ref["slug"]) == (ref_id, "pcb", SLUG)
    retired_at = _at(ref["retired_at"])
    # The rows that were live when the design was deleted carry the time of
    # the ref, so the design as it was deleted can be told from the rows
    # that went earlier. `_full` has none that went earlier.
    for table in ("pcb_instances", "pcb_components", "pcb_nets", "pcb_notes"):
        rows = archive[f"rows/{table}.json"]["rows"]
        assert rows and {_at(row["retired_at"]) for row in rows} == {retired_at}, table
    assert [note["name"] for note in archive["rows/pcb_notes.json"]["rows"]] == [
        "q1",
        "a1",
    ]
    # The delete does not touch the other tables: the board, the copper,
    # the check runs and the snapshot are there as they were.
    for table in (
        "pcb_boards",
        "pcb_copper",
        "pcb_drc_runs",
        "pcb_fixed_copper",
        "pcb_netlist_snapshots",
        "pcb_planes",
        "pcb_routes",
    ):
        assert archive[f"rows/{table}.json"]["rows"], table
    (fixed,) = archive["rows/pcb_fixed_copper.json"]["rows"]
    assert fixed["retired_at"] is None
    assert archive["history.json"]["branch"]["reason"] == "try a wider board"
    # The events, the reason of the delete among them, oldest first.
    events = archive["events.json"]["events"]
    assert [(e["source"], e["op"]) for e in events][-3:] == [
        ("job", "route"),
        ("user", "phase"),
        ("agent", "deleted"),
    ]
    assert events[-1]["payload"] == {"reason": "superseded by exp-next"}
    assert events[-3]["duration_ms"] == 12

    # By its name it is found too, and written the same.
    again = MemoryStore()
    assert export_design(store, again, SLUG) == done
    assert again.names() == documents.names()
    assert [again.revision(n) for n in again.names()] == [
        documents.revision(n) for n in documents.names()
    ]
    # A live design is not written as a retired one.
    pcb.put(id="exp-bare", args=_mini_design())
    live = int(store.get_ref(kind="pcb", id="exp-bare").id)
    with pytest.raises(DesignError, match=rf"pcb {live} \(exp-bare\) is not retired"):
        export_retired(store, documents, live)
    with pytest.raises(DesignError, match="no pcb with the ref id 0"):
        export_retired(store, documents, 0)


def test_a_design_deleted_since_its_export_is_no_design_in_the_files(
    pcb: PcbHandler, store: Any, tmp_path: Path
) -> None:
    ref_id = _full(pcb, store)
    root = tmp_path / "designs"
    documents = DirectoryStore(root, create=True)
    export_design(store, documents, SLUG)
    (root / SLUG / "out").mkdir()
    (root / SLUG / "out" / "gerbers.zip").write_bytes(b"zip")
    (root / SLUG / "README.md").write_text("mine\n")
    assert list_designs(documents) == [SLUG]

    pcb.delete(id=SLUG)
    done = export_retired(store, documents, ref_id)

    assert (done.slug, done.revision) == (SLUG, None)
    assert list_designs(documents) == []
    assert _living(documents.names()) == [f"{SLUG}/out/gerbers.zip"]
    assert (root / SLUG / "README.md").read_text() == "mine\n"
    archive = _archive(documents, SLUG)
    assert archive["ref.json"]["ref"]["retired_at"] is not None
    # No reason was given: the database itself records that the ref went.
    events = archive["events.json"]["events"]
    assert [(e["source"], e["op"]) for e in events][-2:] == [
        ("user", "phase"),
        ("db", "retired"),
    ]
    # Exported again, it is the same documents.
    names = documents.names()
    revisions = [documents.revision(name) for name in names]
    assert export_retired(store, documents, ref_id) == done
    assert documents.names() == names
    assert [documents.revision(name) for name in names] == revisions


def test_a_retired_design_does_not_replace_a_design_that_is_not_its_export(
    pcb: PcbHandler, store: Any
) -> None:
    pcb.put(id="exp-bare", args=_mini_design())
    ref_id = int(store.get_ref(kind="pcb", id="exp-bare").id)
    batch = export_files._plain(board_batch(store, "exp-bare")[0])
    pcb.delete(id="exp-bare")
    documents = MemoryStore()
    # A design of that name that was made in the files.
    write_design(documents, design_from_batch("exp-bare", "Mine", batch), expect=None)
    before = documents.names()
    with pytest.raises(
        DesignError,
        match=rf"exp-bare: .* not an export of pcb {ref_id}, which is retired",
    ):
        export_retired(store, documents, ref_id)
    assert documents.names() == before
    assert load_design(documents, "exp-bare").title == "Mine"


def test_a_retired_design_whose_name_a_later_design_took(
    pcb: PcbHandler, store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The slug is the name of one design. A design made under the name of
    a deleted one takes the slug, and the deleted one has none."""
    pcb.put(id="exp-bare", args=_mini_design())
    old = int(store.get_ref(kind="pcb", id="exp-bare").id)
    pcb.delete(id="exp-bare", reason="start over")
    pcb.put(id="exp-bare", args=_mini_design())
    new = int(store.get_ref(kind="pcb", id="exp-bare").id)
    assert new != old
    assert store.get_ref(kind="pcb", id=old, include_deleted=True).slug is None
    assert (stored_slugs(store), retired_ids(store)) == (["exp-bare"], [old])
    root = tmp_path / "designs"

    pcb_cli.run(_args(root, store.dsn))

    out = capsys.readouterr().out
    documents = DirectoryStore(root)
    assert list_designs(documents) == ["exp-bare"]
    assert _archive(documents, "exp-bare")["ref.json"]["ref"]["id"] == new
    gone = _archive(documents, f"retired-{old}")
    assert (gone["ref.json"]["ref"]["id"], gone["ref.json"]["ref"]["slug"]) == (
        old,
        None,
    )
    assert gone["events.json"]["events"][-1]["payload"] == {"reason": "start over"}
    assert _living(documents.names(f"retired-{old}/")) == []
    assert f"retired-{old}  retired: its archive only" in out
    assert "1 design(s) written" in out
    assert "1 retired design(s) as their archive, 0 not written" in out
    # The name it would get is taken: reported, the others are written.
    pcb.put(id=f"retired-{old}", args=_mini_design())
    with pytest.raises(SystemExit) as stopped:
        pcb_cli.run(_args(tmp_path / "again", store.dsn))
    assert stopped.value.code == pcb_cli.EXIT_REFUSED
    captured = capsys.readouterr()
    assert f"pcb {old}, retired: not written: pcb {old} is retired and has no name" in (
        captured.err
    )
    assert "2 design(s) written" in captured.out
    assert "0 retired design(s) as their archive, 1 not written" in captured.out


def _everything(pcb: PcbHandler, store: Any) -> int:
    """`_full`, and a row in each ``pcb_`` table it leaves empty."""
    ref_id = _full(pcb, store)
    with store.tx() as conn:
        conn.execute(
            "INSERT INTO pcb_net_classes (ref_id, name, rules) VALUES (%s, %s, %s)",
            (ref_id, "power", Jsonb({"clearance_mm": 0.5})),
        )
        conn.execute(
            "INSERT INTO pcb_roles (ref_id, name, voltage_v, fanout) "
            "VALUES (%s, 'pad_driver', 300, 4)",
            (ref_id,),
        )
        conn.execute(
            "INSERT INTO pcb_measures (ref_id, metric, strength, operands) "
            "VALUES (%s, 'separation', 'soft', %s)",
            (ref_id, Jsonb([{"refdes": "U1"}, {"refdes": "U2"}])),
        )
        conn.execute(
            "INSERT INTO pcb_generators (ref_id, name, generator, version, params, "
            "refdes) VALUES (%s, 'ARR1', 'ewod_pad_array', 3, '{}'::jsonb, 'ARR1')",
            (ref_id,),
        )
    return ref_id


def test_every_column_of_every_pcb_table_is_in_a_document(
    pcb: PcbHandler, store: Any
) -> None:
    """The export is a complete copy. The database says which ``pcb_``
    tables and columns there are; each column is a key of every archived
    row of its table, or it is named in ``NOT_EXPORTED`` with the reason.
    A table or a column added to the schema fails here until it is one or
    the other."""
    ref_id = _everything(pcb, store)
    tables = store.pcb_table_columns()
    assert len(tables) >= 20 and all(tables.values())
    archived = store.pcb_archive_rows(ref_id)
    assert sorted(archived) == sorted(tables), "a pcb_ table the archive leaves out"
    empty = sorted(table for table, rows in archived.items() if not rows)
    assert empty == [], "the test design has no row in these tables"

    documents = MemoryStore()
    assert export_design(store, documents, SLUG).left_out == ()
    archive = _archive(documents, SLUG)

    columns = {
        f"{table}.{column}" for table, names in tables.items() for column in names
    }
    assert set(NOT_EXPORTED) <= columns, "NOT_EXPORTED names a column that is not"
    assert all(reason.strip() for reason in NOT_EXPORTED.values())
    missing = []
    for table, names in tables.items():
        document = archive[f"rows/{table}.json"]
        assert document["table"] == table
        assert len(document["rows"]) == len(archived[table])
        for column in names:
            held = [column in row for row in document["rows"]]
            if f"{table}.{column}" in NOT_EXPORTED:
                assert not any(held), f"{table}.{column} is exported after all"
            elif not all(held):
                missing.append(f"{table}.{column}")
    assert missing == []


def test_the_export_names_a_table_it_does_not_know(
    pcb: PcbHandler, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb.put(id="exp-bare", args=_mini_design())
    known = store.pcb_table_columns()
    monkeypatch.setattr(
        type(store),
        "pcb_table_columns",
        lambda self: {**known, "pcb_new_thing": ["id"]},
    )
    done = export_design(store, MemoryStore(), "exp-bare")
    assert done.left_out == ("table pcb_new_thing",)


# --- fixed copper, written back -------------------------------------------------


def _without_id(rows: list[dict[str, Any]]) -> list[str]:
    """Fixed copper rows without the id the database gave each."""
    return sorted(
        canonical_json({k: v for k, v in row.items() if k != "fixed_id"})
        for row in rows
    )


def _fixed_columns(store: Any, ref_id: int, *, retired: bool = False) -> list[str]:
    """The fixed copper of a design as its table holds it, without the ids
    and the times: what a row is."""
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT fc.generator_name, fc.generator, fc.generator_version, "
            "       fc.ctype, fc.layer, n.name, fc.geom, fc.envelope, fc.meta "
            "FROM pcb_fixed_copper fc "
            "LEFT JOIN pcb_nets n ON n.net_id = fc.net_id "
            "WHERE fc.ref_id = %s AND (fc.retired_at IS NOT NULL) = %s",
            (ref_id, retired),
        ).fetchall()
    return sorted(canonical_json(list(row)) for row in rows)


def test_fixed_copper_written_back_from_the_files_is_the_same_rows(
    pcb: PcbHandler, store: Any
) -> None:
    """Fixed copper of two makers (an import and a generator, each with its
    kind, version and its rows' meta) goes to placement.json and back into
    another design: the rows of the table are the same."""
    ref_id = _full(pcb, store)
    board_id = store.pcb_ensure_board(ref_id)
    store.pcb_fixed_copper_put(
        ref_id,
        board_id,
        "ARR1",
        "ewod_pad_array",
        "3",
        [
            {
                "ctype": "via",
                "layer": "F.Cu",
                "net": "GND",
                "geom": {
                    "x": 3.0,
                    "y": 9.0,
                    "dia_mm": 0.6,
                    "drill_mm": 0.3,
                    "span": ["F.Cu", "B.Cu"],
                },
                "meta": {"cell": [0, 1]},
            },
            {
                "ctype": "track",
                "layer": "B.Cu",
                "geom": {
                    "segments": [
                        {"shape": "line", "start": [3.0, 9.0], "end": [6.0, 9.0]}
                    ],
                    "width_mm": 0.15,
                },
            },
        ],
    )
    documents = MemoryStore()
    export_design(store, documents, SLUG)
    design = load_design(documents, SLUG)
    assert {
        (row["generator_name"], row["generator"], row["generator_version"])
        for row in design.fixed_copper
    } == {("__epro_source", "epro_import", "1"), ("ARR1", "ewod_pad_array", "3")}
    assert {canonical_json(row["meta"]) for row in design.fixed_copper} == {
        "{}",
        '{"cell":[0,1]}',
        canonical_json({"source_sha256": "0f" * 32}),
    }

    pcb.put(id="exp-fixed", args=design.batch())
    copy = store.get_ref(kind="pcb", id="exp-fixed")
    copy_board = store.pcb_ensure_board(copy.id)
    assert store.pcb_fixed_copper_restore(copy.id, copy_board, design.fixed_copper) == 3

    original = _fixed_columns(store, ref_id)
    assert len(original) == 3
    assert _fixed_columns(store, copy.id) == original
    assert _without_id(
        export_files._plain(store.pcb_fixed_copper_list(copy_board))
    ) == _without_id(design.fixed_copper)

    # Written again: the same rows, and the earlier ones are retired.
    assert store.pcb_fixed_copper_restore(copy.id, copy_board, design.fixed_copper) == 3
    assert _fixed_columns(store, copy.id) == original
    assert _fixed_columns(store, copy.id, retired=True) == original
    # An empty list is a board without fixed copper.
    assert store.pcb_fixed_copper_restore(copy.id, copy_board, []) == 0
    assert _fixed_columns(store, copy.id) == []


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"generator": None}, "names no generator"),
        ({"net": "NOPE"}, "unknown net"),
    ],
)
def test_a_fixed_copper_row_that_cannot_be_written_retires_nothing(
    pcb: PcbHandler, store: Any, change: dict[str, Any], says: str
) -> None:
    ref_id = _full(pcb, store)
    board_id = store.pcb_ensure_board(ref_id)
    before = _fixed_columns(store, ref_id)
    rows = export_files._plain(store.pcb_fixed_copper_list(board_id))
    with pytest.raises(ValueError, match=says):
        store.pcb_fixed_copper_restore(ref_id, board_id, [*rows, {**rows[0], **change}])
    assert _fixed_columns(store, ref_id) == before
    assert _fixed_columns(store, ref_id, retired=True) == []


# --- the command ---------------------------------------------------------------


def _args(root: Path, dsn: str, *slugs: str) -> argparse.Namespace:
    return argparse.Namespace(
        pcb_cmd="export-files", slugs=list(slugs), root=str(root), database_url=dsn
    )


def test_the_command_writes_every_design_and_reports(
    pcb: PcbHandler, store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref_id = _full(pcb, store)
    store.pcb_merge_board_meta(ref_id, {"process": "flex-2l"})
    pcb.put(id="exp-bare", args=_mini_design())
    assert stored_slugs(store) == ["exp-bare", SLUG]
    before = _state(store, ref_id)
    root = tmp_path / "designs"

    pcb_cli.run(_args(root, store.dsn))

    out = capsys.readouterr().out
    documents = DirectoryStore(root)
    assert list_designs(documents) == ["exp-bare", SLUG]
    full = load_design(documents, SLUG)
    assert f"{SLUG}  {full.revision()}" in out
    assert "  stale: checks/" in out
    assert "not in the files" not in out
    assert "only in the archive" not in out
    assert full.board_meta == {"process": "flex-2l"}
    assert (root / SLUG / "archive" / "rows" / "pcb_boards.json").is_file()
    assert (root / SLUG / "order.json").is_file()
    assert "2 design(s) written" in out and "0 not written" in out
    assert _state(store, ref_id) == before


def test_the_command_goes_on_after_a_design_it_cannot_write(
    pcb: PcbHandler, store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pcb.put(id="exp-bare", args=_mini_design())
    root = tmp_path / "designs"
    with pytest.raises(SystemExit) as stopped:
        pcb_cli.run(_args(root, store.dsn, "exp-none", "exp-bare"))
    assert stopped.value.code == pcb_cli.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "exp-none: not written: no pcb 'exp-none' in the database" in captured.err
    assert "1 design(s) written" in captured.out and "1 not written" in captured.out
    assert list_designs(DirectoryStore(root)) == ["exp-bare"]


def test_the_command_goes_on_after_an_error_nobody_expected(
    pcb: PcbHandler,
    store: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcb.put(id="exp-bare", args=_mini_design())
    pcb.put(id="exp-odd", args=_mini_design())
    export = export_files.export_design

    def _one_breaks(store: Any, documents: Any, slug: str) -> Any:
        if slug == "exp-odd":
            raise KeyError("a row the reader does not know")
        return export(store, documents, slug)

    monkeypatch.setattr(export_files, "export_design", _one_breaks)
    root = tmp_path / "designs"
    with pytest.raises(SystemExit) as stopped:
        pcb_cli.run(_args(root, store.dsn, "exp-odd", "exp-bare"))
    assert stopped.value.code == pcb_cli.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "exp-odd: not written: KeyError: " in captured.err
    assert "1 design(s) written" in captured.out and "1 not written" in captured.out
    assert list_designs(DirectoryStore(root)) == ["exp-bare"]


def test_the_session_of_the_command_cannot_write(pcb: PcbHandler, store: Any) -> None:
    ref_id = _full(pcb, store)
    reader = Store.connect(pcb_cli.read_only_dsn(store.dsn))
    try:
        assert reader.pcb_design_revision(ref_id) == store.pcb_design_revision(ref_id)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            reader.pcb_set_board_phase(ref_id, "fab")
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            reader.pcb_note_insert(ref_id, name="n", kind="question", body="?")
    finally:
        reader.close()
    assert store.pcb_load(ref_id)["board"]["meta"]["phase"] == "routed"


def test_read_only_dsn_keeps_the_options_it_was_given() -> None:
    from psycopg.conninfo import conninfo_to_dict

    plain = conninfo_to_dict(pcb_cli.read_only_dsn("postgresql://u@h:5432/d"))
    assert plain["options"] == "-c default_transaction_read_only=on"
    assert (plain["host"], plain["dbname"], plain["user"]) == ("h", "d", "u")
    kept = conninfo_to_dict(
        pcb_cli.read_only_dsn("host=h dbname=d options='-c statement_timeout=5s'")
    )
    assert kept["options"] == (
        "-c statement_timeout=5s -c default_transaction_read_only=on"
    )


# --- the reader over the documents, against the database -------------------------

# Every difference in representation used below, and why. None excuses a
# difference in an electrical or geometric fact or a finding's actual prose.
_READER_DIFFERENCES = {
    "ids": "ref/board, feature, measure and snapshot ids are local to a reader; compare by names or position, as _named_rows does",
    "times": "JSON carries ISO 8601 text, not datetime objects",
    "revision": "database row hashes and document hashes cannot be computed from each other; compare freshness, not the hash spelling",
    "room_id": "it names a feature by its database id and a feature has no name in a batch; no engine reads room assignment",
    "local_fp_lcsc,local_fp_diff": "the verdict of a put on a design-local footprint against the catalogue's is not in the batch and the reader does not work it out. It follows from two things the files have, no check reads it, and nothing that runs on files does. Tested apart below",
    "graph.instance.label_spot,supply": "the kernel's instance includes these pcb_load facts as well as pcb_graph facts; compare them with pcb_load",
    "graph.board.meta": "the kernel overlays ref/batch metadata and board metadata; compare with both, without the check recorder's bookkeeping or the order document",
    "parts.json absent": "a design never in a database has no catalogue snapshot: description null, params absent, extended false; tested without a database",
    "jobs": "files have no jobs: a job is a ref of precis, not a row of a pcb_ table. The checker reads the pin assignment of the newest topo placement off one; these fixtures have none",
    "copper order": "the database gives the copper of a board in no order (pcb_copper_list has no ORDER BY) and the documents hold it in the order of its canonical JSON; the checker names the two nearest points of a clearance and the witnesses of a split net in the order of the rows. The findings are compared with the database's copper in the documents' order (_InDocumentOrder): every word of every finding is then the same",
    "measure spelling": "a row from before a put converted the builder's measures has the metric near or apart and bare refdes operands; the reader gives today's spelling, as the kernel on files does (rows.measure_row). The strength is as stored, so a gauge stays a gauge and no finding differs",
    "measure feature operand": "{'feature_id': n} is the number a database gave the feature; the export writes the point of the feature, which is what every engine binds it to (eyes.bind_feature_operands). Tested below with a measure the check fails",
    "plane_net feature": _ROWS_NOT_IN_A_BATCH["pcb_features"][1],
}


class _InDocumentOrder:
    """The store, with the copper of a board in the order the documents
    hold it (``_READER_DIFFERENCES``, "copper order"). Nothing else of it is
    changed."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    @staticmethod
    def _ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(rows, key=lambda row: canonical_json(export_files._plain(row)))

    def pcb_fixed_copper_list(self, board_id: int) -> list[dict[str, Any]]:
        return self._ordered(self._store.pcb_fixed_copper_list(board_id))

    def pcb_copper_list(self, board_id: int) -> list[dict[str, Any]]:
        derived = [
            row for row in self._store.pcb_copper_list(board_id) if not row.get("fixed")
        ]
        return self._ordered(derived) + self.pcb_fixed_copper_list(board_id)


def _reader_fixture(pcb: PcbHandler, store: Any, case: str, slug: str) -> int:
    if case == "routed":
        return _full(pcb, store, slug)
    if case == "facts":
        return _with_every_fact(pcb, store, slug)
    if case == "generator":
        pcb.put(
            id=slug,
            args={
                "generators": [
                    {
                        "name": "ARR1",
                        "generator": "ewod_pad_array",
                        "params": {"grid": [3, 3]},
                    }
                ]
            },
        )
    elif case == "old-measure":
        gauge = {
            "metric": "proximity",
            "strength": "gauge",
            "operands": [{"instance": "U1"}, {"instance": "U2"}],
        }
        pcb.put(id=slug, args={**_mini_design(), "measures": [gauge]})
        # As measures of the first installation are stored: written before
        # a put converted the builder's spelling.
        with store.tx() as conn:
            conn.execute(
                "UPDATE pcb_measures SET metric = 'near', operands = %s "
                "WHERE ref_id = %s",
                (Jsonb(["U1", "U2"]), store.get_ref(kind="pcb", id=slug).id),
            )
    else:
        pcb.put(id=slug, args=_mini_design())
    return int(store.get_ref(kind="pcb", id=slug).id)


def _reader_named(rows: list[dict[str, Any]], identity: str | None = None) -> list[str]:
    """The same row comparison as _named_rows, for a public reader's rows."""
    return sorted(
        canonical_json(
            export_files._plain({k: v for k, v in row.items() if k != identity})
        )
        for row in rows
    )


def _reader_graph_expected(store: Any, ref_id: int) -> dict[str, Any]:
    """Unify the two store surfaces the offline kernel combines, explicitly."""
    graph = export_files._plain(store.pcb_graph(ref_id))
    load = store.pcb_load(ref_id)
    by_refdes = {i["refdes"]: i for i in load["instances"]}
    for instance in graph["instances"]:
        instance.pop("room_id", None)
        for key in ("label_spot", "supply"):
            if by_refdes[instance["refdes"]].get(key):
                instance[key] = export_files._plain(by_refdes[instance["refdes"]][key])
    board = graph["board"]
    board["board_id"] = 1
    meta = {
        k: v
        for k, v in board["meta"].items()
        if k not in {"drc_runs_by_phase", "drc_revisions", "drc_scopes"}
    }
    # The batch may encode a non-default stackup in meta for replay.
    batch = board_batch(store, store.get_ref(kind="pcb", id=ref_id).slug)[0]
    board["meta"] = {
        **export_files._plain(batch.get("meta") or {}),
        **meta,
        "slug": store.get_ref(kind="pcb", id=ref_id).slug,
    }
    return graph


def _reader_stored(store: Any, ref_id: int, method: str) -> list[dict[str, Any]]:
    """The rows of one reading method of the database, as the files have
    them where ``_READER_DIFFERENCES`` says they differ."""
    rows = getattr(store, method)(ref_id)
    if method == "pcb_features_list":  # "plane_net feature"
        rows = [row for row in rows if not _not_in_a_batch("pcb_features", row)]
    if method == "pcb_measures_list":  # "measure spelling"
        rows = [
            {**row, **{k: pcb_rows.measure_row(row)[k] for k in ("metric", "operands")}}
            for row in rows
        ]
    return rows


@pytest.mark.parametrize(
    "case", ["mini", "facts", "generator", "routed", "old-measure"]
)
def test_design_reader_matches_every_store_read_and_check_phase(
    pcb: PcbHandler, store: Any, case: str
) -> None:
    """The acceptance proof: export, load the documents alone, compare all
    reading methods and ERC findings at netlist, placed and routed phases.
    No archive participates in the reader or in its construction.
    """
    from precis_pcb.design_reader import DesignReader

    slug = f"reader-{case}"
    ref_id = _reader_fixture(pcb, store, case, slug)
    board_id = int(store.pcb_load(ref_id)["board"]["board_id"])
    documents = MemoryStore()
    before = _state(store, ref_id)
    export_design(store, documents, slug)
    reader = DesignReader(load_design(documents, slug))
    assert _READER_DIFFERENCES
    assert canonical_json(reader.pcb_graph(1)) == canonical_json(
        _reader_graph_expected(store, ref_id)
    )
    for method, identity in (
        ("pcb_features_list", "feature_id"),
        ("pcb_measures_list", "measure_id"),
        ("pcb_planes_list", None),
        ("pcb_route_status", None),
    ):
        assert _reader_named(getattr(reader, method)(1), identity) == _reader_named(
            _reader_stored(store, ref_id, method), identity
        ), method
    # The fixtures that have what _READER_DIFFERENCES names do have it.
    if case == "facts":
        assert "plane_net" in {f["ftype"] for f in store.pcb_features_list(ref_id)}
    if case == "old-measure":
        (old,), (new,) = store.pcb_measures_list(ref_id), reader.pcb_measures_list(1)
        assert (old["metric"], old["operands"]) == ("near", ["U1", "U2"])
        assert (new["metric"], new["strength"]) == ("proximity", "gauge")
        assert new["operands"] == [{"instance": "U1"}, {"instance": "U2"}]
    # Copper is deliberately compared in canonical order, including fixed
    # rows and their fixed:true flag: the copper of the reader is that of
    # the current routes.json and the fixed copper of placement.json.
    for method in ("pcb_copper_list", "pcb_fixed_copper_list"):
        assert _reader_named(getattr(reader, method)(1)) == _reader_named(
            getattr(store, method)(board_id)
        ), method
    for method in (
        "pcb_generators_for",
        "pcb_local_footprints_for",
        "pcb_footprints_for",
    ):
        assert canonical_json(getattr(reader, method)(1)) == canonical_json(
            export_files._plain(getattr(store, method)(ref_id))
        ), method
    snapshot = store.pcb_netlist_snapshot_latest(ref_id)
    got = reader.pcb_netlist_snapshot_latest(1)
    assert (snapshot is None) == (got is None)
    if snapshot is not None:
        assert {
            k: v for k, v in got.items() if k != "snapshot_id"
        } == export_files._plain(
            {k: v for k, v in snapshot.items() if k != "snapshot_id"}
        )
    assert (
        reader.pcb_board_ref_id(1) == 1 and store.pcb_board_ref_id(board_id) == ref_id
    )
    expected_ref, got_ref = (
        store.get_ref(kind="pcb", id=ref_id),
        reader.get_ref(kind="pcb", id=1),
    )
    assert (got_ref.slug, got_ref.title, got_ref.meta) == (
        expected_ref.slug,
        expected_ref.title,
        export_files._plain(expected_ref.meta),
    )
    assert (
        reader.recent_refs(["job"], parent_id=1, limit=50)
        == store.recent_refs(["job"], parent_id=ref_id, limit=50)
        == []
    )
    for phase in (None, "netlist", "placed", "routed"):
        run, found = store.pcb_drc_previous_run(board_id, phase=phase)
        assert reader.pcb_drc_previous_run(1, phase=phase) == (
            run,
            export_files._plain(found),
        )
        fresh = store.pcb_drc_run_freshness(ref_id, run)
        got_fresh = reader.pcb_drc_run_freshness(1, run)
        if fresh is None:
            assert got_fresh is None
        else:
            assert {
                k: v
                for k, v in got_fresh.items()
                if k not in ("recorded_revision", "current_revision")
            } == export_files._plain(
                {
                    k: v
                    for k, v in fresh.items()
                    if k not in ("recorded_revision", "current_revision")
                }
            )

    # A measure's surrogate id appears in its message. Replace that id by
    # the row's position on both sides, rather than dropping the message.
    def findings(
        source: Any, identity: int, design: dict[str, Any], phase: str
    ) -> list[tuple[str, str, str, str]]:
        ran = check_run.run(source, identity, design, erc=True, eval_phase=phase)
        assert ran is not None
        measures = source.pcb_measures_list(identity)
        names = {m["measure_id"]: f"measure-{i}" for i, m in enumerate(measures, 1)}
        import re

        return sorted(
            (
                f.rule,
                f.severity,
                f.to_row()["finding_key"],
                re.sub(r"measure #(\d+)", lambda m: names[int(m[1])], f.detail),
            )
            for f in ran.findings
        )

    for phase in ("netlist", "placed", "routed"):
        assert findings(reader, 1, reader.pcb_graph(1), phase) == findings(
            _InDocumentOrder(store), ref_id, store.pcb_load(ref_id), phase
        ), phase
    assert _state(store, ref_id) == before


def test_catalogue_facts_export_and_passive_checks(pcb: PcbHandler, store: Any) -> None:
    """All three graph columns survive parts.json; unknown parts are
    listed, and the same passive-rating error is visible without a DB.
    """
    from precis_pcb.design_reader import DesignReader
    from precis_pcb.rows import export_footprint_row, normalize_footprint

    params = {
        "_category": "Capacitors / Multilayer Ceramic Capacitors MLCC - SMD/SMT",
        "Capacitance": "100nF",
        "Voltage Rating": "16V",
        "Temperature Coefficient": "X7R",
    }
    with store.tx() as conn:
        conn.execute(
            "INSERT INTO parts (lcsc, package, description, params, basic) VALUES ('C9001', '0402', %s, %s, false)",
            (
                "100nF ±10% 16V X7R 0402 Multilayer Ceramic Capacitors MLCC",
                Jsonb(params),
            ),
        )
    _, footprint = normalize_footprint(
        {
            "name": "cap",
            "pads": [
                {"number": "1", "shape": "rect", "x": -1, "y": 0, "w": 0.6, "h": 0.6},
                {"number": "2", "shape": "rect", "x": 1, "y": 0, "w": 0.6, "h": 0.6},
            ],
        }
    )
    store.part_footprint_put("C9001", footprint)
    pcb.put(
        id="reader-catalogue",
        args={
            "components": [
                {
                    "refdes": "C1",
                    "part_lcsc": "C9001",
                    "x": 0,
                    "y": 0,
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
                {
                    "refdes": "U1",
                    "part_lcsc": "C99999999",
                    "x": 20,
                    "y": 0,
                    "pins": [{"name": "1", "nc": True}],
                },
            ],
            "nets": [{"name": "VCC", "voltage": 5.0}, {"name": "GND", "voltage": 0.0}],
            "connections": [
                {"net": "VCC", "refdes": "C1", "pin": "1"},
                {"net": "GND", "refdes": "C1", "pin": "2"},
            ],
        },
    )
    ref_id = store.get_ref(kind="pcb", id="reader-catalogue").id
    # Lower the rating after the judged put: the export must carry a
    # catalogue fact that actually fails an electrical check.
    params["Voltage Rating"] = "2V"
    with store.tx() as conn:
        conn.execute(
            "UPDATE parts SET params = %s WHERE lcsc = 'C9001'", (Jsonb(params),)
        )
    assert store.pcb_catalog_parts_for(ref_id) == {
        "C9001": {
            "description": "100nF ±10% 16V X7R 0402 Multilayer Ceramic Capacitors MLCC",
            "params": params,
            "basic": False,
        }
    }
    documents = MemoryStore()
    export_design(store, documents, "reader-catalogue")
    design = load_design(documents, "reader-catalogue")
    assert design.parts == {
        "parts": store.pcb_catalog_parts_for(ref_id),
        "missing": ["C99999999"],
    }
    assert documents.read_json("reader-catalogue/parts.json")["form"] == 1
    reader = DesignReader(design)
    for key in ("part_description", "part_params", "extended_part"):
        assert reader.pcb_graph(1)["instances"][0].get(key) == store.pcb_graph(ref_id)[
            "instances"
        ][0].get(key)
    assert reader.pcb_footprints_for(1)["C9001"] == export_footprint_row(
        "C9001", store.part_footprint_get("C9001")
    )
    for phase in ("netlist", "placed", "routed"):

        def rated(
            source: Any, identity: int, graph: dict[str, Any], phase: str = phase
        ) -> list[tuple[str, str, str, str]]:
            ran = check_run.run(source, identity, graph, erc=True, eval_phase=phase)
            assert ran is not None
            return sorted(
                (f.rule, f.severity, f.to_row()["finding_key"], f.detail)
                for f in ran.findings
                if f.rule == "passive_rating"
            )

        expected = rated(store, ref_id, store.pcb_load(ref_id))
        assert expected and any(row[1] == "error" for row in expected)
        assert rated(reader, 1, reader.pcb_graph(1)) == expected


def test_export_keeps_stored_generator_output_and_reports_behind(
    pcb: PcbHandler,
    store: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from precis_pcb import generators
    from precis_pcb.design_reader import DesignReader

    slug = "reader-behind"
    ref_id = _reader_fixture(pcb, store, "generator", slug)
    version = generators.VERSIONS["ewod_pad_array"]
    with store.tx() as conn:
        conn.execute(
            "UPDATE pcb_generators SET version = %s WHERE ref_id = %s",
            (version - 1, ref_id),
        )
        conn.execute(
            "UPDATE pcb_features SET geom = geom || %s WHERE ref_id = %s AND note = 'generator:ARR1'",
            (Jsonb({"stored_marker": True}), ref_id),
        )
    expected_features = store.pcb_features_list(ref_id)
    expected_measures = store.pcb_measures_list(ref_id)
    pcb_cli.run(_args(tmp_path, store.dsn, slug))
    assert (
        f"  generator behind: ARR1, stored version {version - 1}, code {version}"
        in capsys.readouterr().out
    )
    design = load_design(DirectoryStore(tmp_path), slug)
    assert design.generated["ARR1"]["version"] == version - 1
    assert "features" not in design.board and "measures" not in design.board

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("a stored generator was expanded by today's code")

    monkeypatch.setattr(generators, "expand", forbidden)
    reader = DesignReader(design)
    assert _reader_named(reader.pcb_features_list(1), "feature_id") == _reader_named(
        expected_features, "feature_id"
    )
    assert _reader_named(reader.pcb_measures_list(1), "measure_id") == _reader_named(
        expected_measures, "measure_id"
    )
    assert reader.pcb_generators_for(1) == store.pcb_generators_for(ref_id)


@pytest.mark.parametrize("phase", ["netlist", "placed", "routed"])
def test_export_stamps_routes_for_every_check_scope(
    pcb: PcbHandler, store: Any, phase: str
) -> None:
    ref_id = _full(pcb, store)
    ran = check_run.run(
        store, ref_id, store.pcb_load(ref_id), erc=True, eval_phase=phase, record=True
    )
    assert ran is not None
    documents = MemoryStore()
    export_design(store, documents, SLUG)
    design = load_design(documents, SLUG)
    check = next(c for c in design.checks if c["run"] == ran.run_id)
    assert check["for"] == design.revision()
    assert check["routes"] == content_hash(design.routes_document())
    assert check["scope"] == (phase if phase in ("netlist", "placed") else "full")


def test_the_verdict_on_a_local_footprint_is_not_in_the_readers_graph(
    pcb: PcbHandler, store: Any
) -> None:
    """The verdict of a design-local footprint against the catalogue's is
    in the graph of the database and not in the reader's
    (``_READER_DIFFERENCES``). The fixtures of the acceptance test have no
    part with both a local footprint and a catalogue number."""
    from precis_pcb.design_reader import DesignReader

    batch = _mini_design()
    batch["components"][0]["part_lcsc"] = "C99999999"
    pcb.put(id="reader-verdict", args=batch)
    ref_id = store.get_ref(kind="pcb", id="reader-verdict").id
    original = store.pcb_graph(ref_id)["instances"][0]
    assert original["local_fp_lcsc"] == "uncached"
    documents = MemoryStore()
    export_design(store, documents, "reader-verdict")
    reader = DesignReader(load_design(documents, "reader-verdict"))
    assert "local_fp_lcsc" not in reader.pcb_graph(1)["instances"][0]


def test_a_measure_bound_to_a_feature_is_exported_as_its_point(
    pcb: PcbHandler,
    store: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A measure names a feature by the number the database gave it, and a
    feature has no number in the files. The export writes the point of the
    feature, and the check on the files fails the measure as the check on
    the database does. A measure that names a feature that is not there
    resolves to nothing in the database; it is not in ``board.json``, the
    export says so, and the archive has it."""
    from precis_pcb.design_reader import DesignReader

    slug = "reader-bound"
    batch = _mini_design()
    batch["features"].append({"ftype": "fiducial", "x": 3.0, "y": 9.0})
    pcb.put(id=slug, args=batch)
    ref_id = int(store.get_ref(kind="pcb", id=slug).id)
    mark = next(f for f in store.pcb_features_list(ref_id) if f["ftype"] == "fiducial")
    with store.tx() as conn:
        for strength, feature_id in (
            ("hard", mark["feature_id"]),
            ("soft", mark["feature_id"] + 1000),
        ):
            conn.execute(
                "INSERT INTO pcb_measures "
                "(ref_id, metric, goal, strength, operands, reason, meta) "
                "VALUES (%s, 'align', 0.05, %s, %s, 'U1 on the mark', %s)",
                (
                    ref_id,
                    strength,
                    Jsonb([{"instance": "U1"}, {"feature_id": feature_id}]),
                    Jsonb({"axis": "x"}),
                ),
            )

    pcb_cli.run(_args(tmp_path, store.dsn, slug))
    assert (
        "  not in board.json: 1 measure(s) that name a feature that is not there"
        in capsys.readouterr().out
    )
    documents = DirectoryStore(tmp_path)
    design = load_design(documents, slug)
    (measure,) = design.board["measures"]
    assert measure["operands"] == [{"instance": "U1"}, {"point": [3.0, 9.0]}]
    assert measure["strength"] == "hard"
    archived = _archive(documents, slug)["rows/pcb_measures.json"]["rows"]
    assert sorted(row["operands"][1]["feature_id"] for row in archived) == [
        mark["feature_id"],
        mark["feature_id"] + 1000,
    ]

    def failed(source: Any, identity: int, graph: dict[str, Any]) -> list[Any]:
        ran = check_run.run(source, identity, graph, erc=True, eval_phase="placed")
        assert ran is not None
        return sorted(
            (f.severity, f.to_row()["finding_key"], f.detail.split("(measure")[0])
            for f in ran.findings
            if f.rule == "measure"
        )

    reader = DesignReader(design)
    expected = failed(store, ref_id, store.pcb_load(ref_id))
    assert [severity for severity, _key, _detail in expected] == ["error"]
    assert failed(reader, 1, reader.pcb_graph(1)) == expected


def test_the_export_says_what_board_json_leaves_out(
    pcb: PcbHandler,
    store: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _with_every_fact(pcb, store, "exp-said")
    pcb_cli.run(_args(tmp_path, store.dsn, "exp-said"))
    assert (
        "  not in board.json: 1 plane_net feature(s) that name no net (In1.Cu)\n"
        in capsys.readouterr().out
    )
    # The reader, and with it the check on the files, takes the design: a
    # plane_net feature without a net refuses the planes of a batch.
    from precis_pcb.design_reader import DesignReader

    reader = DesignReader(load_design(DirectoryStore(tmp_path), "exp-said"))
    assert [(p["layer"], p["net"]) for p in reader.pcb_planes_list(1)] == [
        ("F.Cu", "GND")
    ]
