"""Converting an old export preserves the authored batch, stamps and side files."""

import argparse
import json
from pathlib import Path

import pytest
from mcp_dispatch_store import DirectoryStore, MemoryStore

from precis_pcb.cli import pcb
from precis_pcb.convert_designs import convert_design, convert_designs
from precis_pcb.design_files import DesignError, join_batch, list_designs, load_design
from tests.port_data import ROOT

OLD = Path(__file__).parent / "fixtures" / "designs-0.3.0"


def test_all_frozen_designs_convert(capsys):
    recordings = [
        p
        for p in sorted(ROOT.rglob("board.json"))
        if {"before", "after", "documents"}.intersection(p.relative_to(ROOT).parts)
    ]
    assert recordings
    for board_path in recordings:
        root = board_path.parent
        source, dest = DirectoryStore(root.parent), MemoryStore()
        slug = root.name
        assert convert_designs(source, dest, [slug]) == 0
        assert capsys.readouterr().out == f"PASS {slug}\n"
        back = load_design(dest, slug)
        assert (
            back.revision() == json.loads((root / "head.json").read_bytes())["revision"]
        )
        board = json.loads(board_path.read_bytes())
        placement = json.loads((root / "placement.json").read_bytes())
        assert back.title == board["title"]
        assert back.batch() == join_batch(board["batch"], placement["poses"])
        assert len(dest.versions(f"{slug}/design.json")) == 1
        assert back.log[-1] == dict(
            op="convert",
            at=None,
            before=None,
            after=back.revision(),
            version=dest.revision(f"{slug}/design.json"),
        )


def test_directory_command_and_unchanged_source(tmp_path, capsys):
    parser = argparse.ArgumentParser()
    pcb.add_parser(parser.add_subparsers())
    args = parser.parse_args(
        ["pcb", "convert-designs", "--from", str(OLD), "--to", str(tmp_path)]
    )
    source = DirectoryStore(OLD)
    before = [source.read(n) for n in source.names()]
    pcb.run(args)  # The host dispatches the module entry point.
    assert capsys.readouterr().out == "PASS blinky\n"
    dest = DirectoryStore(tmp_path)
    assert list_designs(dest) == ["blinky"]
    design = load_design(dest, "blinky")
    assert design.stale() == []
    assert design.script.encode() == source.read_bytes("blinky/main.py")
    assert design.revision() == source.read_json("blinky/head.json")["revision"]
    assert dest.read_bytes("blinky/log.jsonl").startswith(
        source.read_bytes("blinky/log.jsonl")
    )
    assert dest.names() == [
        "blinky/checks/0001.json",
        "blinky/design.json",
        "blinky/log.jsonl",
        "blinky/notes.jsonl",
    ]
    assert [source.read(n) for n in source.names()] == before
    for n in ("blinky/notes.jsonl", "blinky/checks/0001.json"):
        assert dest.read(n) == source.read(n)
    assert not list_designs(source)
    with pytest.raises(
        DesignError, match="blinky.*precis pcb convert-designs --from SOURCE --to DEST"
    ):
        load_design(source, "blinky")


def test_failures_are_per_slug_and_reported(capsys):
    source, dest = MemoryStore(), MemoryStore()
    fixture = DirectoryStore(OLD)
    board = fixture.read_json("blinky/board.json")
    source.write_json("bad/board.json", {"form": 1}, expect=None)
    source.write_json("missing/board.json", board, expect=None)
    source.write_json(
        "missing/head.json", fixture.read_json("blinky/head.json"), expect=None
    )
    source.write_json("valid/board.json", board, expect=None)
    source.write_json(
        "valid/profile.json",
        {
            "form": 1,
            "for": "0" * 64,
            "units": "mm",
            "thickness_mm": 1.6,
            "outline": [],
            "holes": [],
            "blocks": [],
            "keepouts": [],
        },
        expect=None,
    )
    source.write_bytes("valid/runs/1/art.bin", b"\x00\xff", expect=None)
    source.write_json("valid/archive/ref.json", {"form": 1}, expect=None)
    raw = b' { "op": "import" }'
    source.write_bytes("valid/log.jsonl", raw, expect=None)
    assert convert_designs(source, dest) == 1
    bad, missing, ok = capsys.readouterr().out.splitlines()
    assert bad.startswith("FAIL bad: ") and "'batch' is missing" in bad
    assert missing.startswith("FAIL missing: head.json names missing ")
    assert ok == "PASS valid" and not dest.names("bad/") and not dest.names("missing/")
    assert dest.read_bytes("valid/log.jsonl").startswith(raw + b"\n")
    for n in ("valid/runs/1/art.bin", "valid/archive/ref.json", "valid/profile.json"):
        assert source.read(n) == dest.read(n)
    # A second conversion of the same seven inputs makes the same initial version and log.
    again = MemoryStore()
    convert_design(source, again, "valid")
    assert [again.read(n) for n in again.names()] == [
        dest.read(n) for n in dest.names()
    ]
