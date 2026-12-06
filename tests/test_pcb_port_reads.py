"""Coverage of the read judge and its opt-in database recorder."""

import json
import os
import re
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from precis_geom import trace
from precis_pcb import design_ops
from precis_pcb import handler as pcb
from precis_pcb.design_files import design_from_batch, write_design
from precis_pcb.design_reader import RecordsRequired
from precis_pcb.docstore import DirectoryStore
from precis_pcb.handler import _VIEW_ALIASES
from tests.host_memory import MemoryHost
from tests.port_data import recording
from tests.port_reads import (
    CASES,
    DIFFERS,
    HISTORY_CASES,
    LIVE_ONLY,
    OPEN,
    answer,
    documents_host,
    dump,
)
from tests.test_pcb_frames_view import _E2E_SCRIPT
from tests.workspaces._script import load_script


def _handler(host, records=None):
    return pcb.PcbHandler(
        hub=SimpleNamespace(store=records, embedder=None, emit_hint=lambda hint: None),
        host=host,
    )


def _one_part():
    return design_from_batch(
        "one",
        "One part",
        {
            "components": [{"refdes": "U1", "part": "C123"}],
            "nets": [],
            "connections": [],
        },
    )


@pytest.mark.parametrize(
    ("outcome", "summary", "cells"),
    [
        ("hit", "1 re-catalogued, 0 absent from the JLCPCB catalog", "23\t—\tok\t0m"),
        (
            "miss",
            "0 re-catalogued, 1 absent from the JLCPCB catalog",
            "—\t—\tabsent from jlcpcb.com\t—",
        ),
        (
            "error: timeout",
            "0 re-catalogued, 0 absent from the JLCPCB catalog, 1 failed: C123",
            "—\t—\tnot in catalog\t—",
        ),
    ],
)
def test_stale_availability_uses_the_host_catalog(outcome, summary, cells, monkeypatch):
    host = MemoryHost()
    write_design(host.documents(), _one_part(), expect=None)
    if outcome == "hit":
        host.catalog.parts["C123"] = {
            "stock": 1,
            "refreshed_at": "2000-01-01T00:00:00Z",
        }
    host.catalog.refreshes["C123"] = outcome
    refresh = host.catalog.refresh

    def refresh_part(number):
        result = refresh(number)
        if result == "hit":
            host.catalog.parts[number] = {
                "stock": 23,
                "refreshed_at": datetime.now(UTC),
            }
        return result

    monkeypatch.setattr(host.catalog, "refresh", refresh_part)
    body = _handler(host).get(id="one", view="availability").body
    assert body.splitlines() == [
        "# availability — 1 BOM line(s)",
        "live refresh (1 stale): " + summary,
        "{refdes\tqty\tlcsc\tmfr_part\tlib\tstock\t$ea\tlifecycle\tfetched}",
        "U1\t1\tC123\t—\t—\t" + cells,
    ]


def test_frames_read_the_script_trace_from_documents(tmp_path):
    script = load_script(tmp_path, _E2E_SCRIPT)
    with trace.run(work_root=tmp_path) as run:
        batch = script.build().to_batch()
        doc = run.dump()
    root = next(frame["key"] for frame in doc["frames"] if frame["parent"] is None)
    batch["meta"] = {"generated": {"trace": {"root": root, "run_job": 73}}}
    # The export keeps the net's maker with its other stored metadata.
    net = batch["nets"][0]
    net.setdefault("meta", {})["frame"] = net.pop("frame")
    design = design_from_batch("script", "Script", batch)
    design.trace = doc
    host = MemoryHost()
    write_design(host.documents(), design, expect=None)
    handler = _handler(host)
    assert handler.get(id="script", view="frames").body.splitlines() == [
        "trace — workspace None, 6 frames",
        "bound entities: 2 parts, 1 nets",
        "  ?",
        'asks: "refdes": "<refdes>" or "net": "<name>" or "frame": "<key|id>"',
    ]
    assert handler.get(id="script", view="frames", args={"refdes": "U1"}).body == (
        "main.py:4 main.build → pcb.Board.part(pins=<list 1 43de3a417d75f481>,refdes=U1)"
        " · made 1 parts"
    )
    net_chain = handler.get(id="script", view="frames", args={"net": "VCC"}).body
    assert "main.py:4 main.build → pcb.Board.wire" in net_chain
    assert net_chain.endswith(" · made 1 nets")


def test_directory_log_renders_operations_with_and_without_times(tmp_path):
    class Documents(DirectoryStore):
        def thing(self, slug):
            return 17 if slug == "one" else None

    documents = Documents(tmp_path)
    design = _one_part()
    design.log.append({"op": "import"})
    write_design(documents, design, expect=None)
    design_ops.run(documents, "one", {"op": "phase", "phase": "netlist"})
    host = SimpleNamespace(documents=lambda: documents, catalog=MemoryHost().catalog)
    records = SimpleNamespace(
        tags_for=lambda number: [], links_for=lambda number, **kwargs: []
    )
    handler = _handler(host, records)
    lines = handler.get(id="one", view="log").body.splitlines()
    assert any(line.startswith("\t\timport\t") for line in lines)
    assert any("\tphase\t" in line for line in lines)
    raw = handler.get(id="one", view="raw").body
    assert "created_at: " not in raw and "updated_at: " not in raw


def test_raw_uses_board_and_head_version_times():
    host = MemoryHost()
    documents = host.documents()
    design = _one_part()
    board = "one/board.json"
    documents.write_json(board, design.board_document(), expect=None)
    design.title = "Renamed"
    documents.write_json(
        board, design.board_document(), expect=documents.revision(board)
    )
    records = SimpleNamespace(
        tags_for=lambda number: [], links_for=lambda number, **kwargs: []
    )
    handler = _handler(host, records)
    created = documents.versions(board)[-1].at

    def check(updated):
        text = handler.get(id="one", view="raw").body
        assert f"created_at: {created}\n" in text
        assert f"updated_at: {updated}\n" in text

    check(documents.versions(board)[0].at)
    design_ops.run(documents, "one", {"op": "phase", "phase": "netlist"})
    design_ops.run(documents, "one", {"op": "phase", "phase": "netlist"})
    updated = documents.versions("one/head.json")[0].at
    assert updated != documents.versions(board)[0].at
    check(updated)


@pytest.mark.parametrize(
    ("view", "method"), [("links", "links_for"), ("raw", "tags_for")]
)
def test_links_need_the_host_records(view, method):
    host = MemoryHost()
    write_design(host.documents(), _one_part(), expect=None)
    with pytest.raises(RecordsRequired, match=method):
        _handler(host).get(id="one", view=view)


def test_every_view_and_alias_has_a_case():
    inventory = json.loads(
        Path(__file__).with_name("port_inventory.json").read_text(encoding="utf-8")
    )
    covered = {case.view for case in [*CASES, *HISTORY_CASES]}
    assert set(inventory["views"]) | set(_VIEW_ALIASES) <= covered


def test_case_names_are_unique():
    names = [case.name for case in CASES]
    assert len(names) == len(set(names))


_OUT = os.environ.get("PRECIS_PCB_JUDGE_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_JUDGE_OUT to an output directory",
)
def test_the_judge_is_recorded(store):
    # History has no database recording. Its cases run on a MemoryHost.
    dump(store, Path(os.environ["PRECIS_PCB_JUDGE_OUT"]))


_JUDGE = recording("reads")


def _compare(directory, case, monkeypatch, *, records=None, export_root=None):
    meta = json.loads((directory / "meta.json").read_bytes())
    host = documents_host(directory, records=records)
    handler = _handler(host, records)
    if case.name == "004-availability":
        # The catalogue was fresh at recording time. Reproduce both the
        # fetched-age column and the decision whether a refresh is due.
        stamp = meta["catalog"]["availability"][0]["refreshed_at"]

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(stamp).astimezone(tz)

        monkeypatch.setattr(pcb, "datetime", Clock)
    read = case
    if export_root is not None:
        # Keep concurrent export cases in their own output directories.
        monkeypatch.setattr(tempfile, "tempdir", str(export_root))
        if case.args and "dir" in case.args:
            read = replace(
                case, args={**case.args, "dir": str(export_root / meta["slug"])}
            )
    actual = answer(handler, meta["slug"], read)
    expected = (directory / "views" / (case.name + ".txt")).read_bytes().decode()

    def normalize(body):
        for root in (
            Path(tempfile.gettempdir()).resolve(),
            Path(tempfile.gettempdir()),
        ):
            prefix = str(root / meta["slug"]) + "/"
            body = re.sub(
                "^" + re.escape(prefix),
                "/tmp/" + meta["slug"] + "/",
                body,
                flags=re.MULTILINE,
            )
        if case.name in {"057-drc", "058-check", "094-drc", "095-check"}:
            body = re.sub(
                r"(?<=Z \()\d+(?:s|min|h|d) ago(?=\) — the board is unchanged)",
                "<age>",
                body,
            )
        if case.name in DIFFERS:
            pattern, _ = DIFFERS[case.name]
            body = "".join(
                line
                for line in body.splitlines(keepends=True)
                if not re.search(pattern, line)
            )
        return body

    if case.name in OPEN:
        assert normalize(actual) != normalize(expected), case.name
    else:
        assert normalize(actual) == normalize(expected), case.name


@pytest.mark.skipif(
    not _JUDGE or not Path(_JUDGE).is_dir(),
    reason="set PRECIS_PCB_JUDGE_DIR to the recording",
)
@pytest.mark.parametrize(
    "case", [c for c in CASES if c.name not in LIVE_ONLY], ids=lambda c: c.name
)
def test_documents_answer_as_the_recording(case, monkeypatch, tmp_path):
    _compare(Path(_JUDGE) / case.design, case, monkeypatch, export_root=tmp_path)


def test_documents_answer_as_the_database(store, tmp_path, monkeypatch):
    dump(store, tmp_path)
    for case in CASES:
        with monkeypatch.context() as patch:
            _compare(tmp_path / case.design, case, patch, records=store)


@pytest.mark.parametrize("case", HISTORY_CASES)
def test_history_on_memory_host(case):
    host = MemoryHost()
    write_design(host.documents(), _one_part(), expect=None)
    handler = _handler(host)
    handler.put(id="one", args={"op": "phase", "phase": "placed"})
    handler.put(id="one", args={"op": "profile", "profile": "prototype"})
    operations = [
        line.split()[:2] for line in answer(handler, "one", case).splitlines()
    ]
    expected = [["3", "profile"], ["2", "phase"], ["1", "put"]]
    assert operations == expected[: (case.args or {}).get("limit")]
