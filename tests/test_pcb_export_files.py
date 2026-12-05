"""``precis pcb export-files``: a stored design as design files, proven on
the test database.

The design the tests export has everything the form carries: fixed copper,
an authored plane and a derived one, router copper and a route sketch, the
two run summaries, an authored phase, two check runs (one the design has
moved on from, one current), a netlist snapshot, notes, and one key of the
board row the form has no place for.

What is proven:

- the documents give back the batch the database gives, and each other
  document is what its store reader returns;
- the export changes nothing in the database, and the command's session
  cannot;
- a design that has not changed exports to the same documents;
- the exported batch, put into the database under another name and
  exported again, gives the same authored documents, and the two designs
  check alike.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import psycopg
import pytest

from precis.dispatch import Hub
from precis.store import Store
from precis_pcb import check_run, export_files
from precis_pcb.board_script import board_batch
from precis_pcb.cli import pcb as pcb_cli
from precis_pcb.design_files import (
    Design,
    DesignError,
    content_hash,
    list_designs,
    load_design,
)
from precis_pcb.docstore import DirectoryStore, MemoryStore, canonical_json
from precis_pcb.export_files import export_design, stored_batch, stored_slugs
from precis_pcb.handler import PcbHandler

from .test_pcb_declared_pins import _mini_design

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
    assert documents.names() == [
        f"{SLUG}/board.json",
        f"{SLUG}/checks/0001.json",
        f"{SLUG}/checks/0002.json",
        f"{SLUG}/log.jsonl",
        f"{SLUG}/notes.jsonl",
        f"{SLUG}/placement.json",
        f"{SLUG}/routes.json",
        f"{SLUG}/snapshots/0001.json",
    ]
    design = load_design(documents, SLUG)
    assert done.revision == design.revision()
    assert done.stale == (f"checks/{runs[0]}",) == tuple(design.stale())
    assert done.left_out == ("board meta jlc_order",)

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
    second = export_design(store, documents, SLUG)

    assert second.revision == first.revision, "routes are not part of the revision"
    names = documents.names(SLUG + "/")
    assert f"{SLUG}/routes.json" not in names
    assert f"{SLUG}/out/gerbers.zip" in names and f"{SLUG}/README.md" in names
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
    assert documents.names() == ["exp-bare/board.json", "exp-bare/placement.json"]
    assert done.stale == () and done.left_out == ()
    design = load_design(documents, "exp-bare")
    assert design.phase is None and design.routes is None and design.checks == []
    stored = export_files._plain(board_batch(store, "exp-bare")[0])
    assert _ordered(stored_batch(design)) == _ordered(stored)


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
    assert "  not in the files: board meta jlc_order" in out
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
