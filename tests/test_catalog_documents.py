"""PCB catalogue setup, both dump formats and the footprint migration."""

import argparse
import json
import sqlite3
from contextlib import closing

import pytest
from mcp_dispatch_store import DirectoryStore, MemoryStore

from precis.errors import BadInput
from precis_pcb import catalog
from precis_pcb.cli import pcb
from precis_pcb.design_files import list_designs
from precis_pcb.host import NAMESPACE
from precis_pcb.load_footprints import load_footprints
from tests.host_memory import ReferenceCatalog


@pytest.mark.parametrize("version", [1, 2])
def test_lookup_matches_reference(tmp_path, monkeypatch, version):
    monkeypatch.setenv("PRECIS_PCB_JLCPARTS", str(tmp_path))
    path = tmp_path / "cache.sqlite3"
    reference = ReferenceCatalog()
    with closing(sqlite3.connect(path)) as conn, conn:
        for i in range(3):
            raw = dict(
                lcsc=1234 + i,
                manufacturer=f"maker {i}",
                mfr=["Straße", "STRASSE", "other"][i],
                package=["0805", "0603", "0805"][i],
                stock=23,
            )
            if version == 1:
                raw.update(basic=1, extra={"Height": "1 mm"}, price=[{"price": 0.02}])
                table = "components"
            else:
                raw.update(
                    library_type="base",
                    present=int(i != 2),
                    attributes='{"Height": "1 mm"}',
                    price="1-:0.02",
                    assembly_mode="smtWeld",
                )
                table = "jlc_components"
            if i == 0:
                conn.execute(
                    f"CREATE TABLE {table} (lcsc INTEGER PRIMARY KEY, {', '.join(k for k in raw if k != 'lcsc')})"
                )
            conn.execute(
                f"INSERT INTO {table} VALUES ({', '.join('?' for _ in raw)})",
                [
                    json.dumps(v) if isinstance(v, (list, dict)) else v
                    for v in raw.values()
                ],
            )
            if raw.get("present", 1):
                part = catalog.normalize_jlcparts_row(raw)
                reference.parts[part["lcsc"]] = part
    original = path.read_bytes()
    for number in ("C1234", "C1235", "C1236", "C9999"):
        assert catalog.part(number) == reference.part(number)
    for mpn in ("strasse", "STRAS", "other"):
        assert catalog.with_mpn(mpn) == reference.with_mpn(mpn)
    for package in ("0805", "0603", "missing"):
        assert catalog.in_package(package) == reference.in_package(package)
    assert path.read_bytes() == original


@pytest.mark.parametrize("missing", ["unset", "absent", "wrong file"])
def test_unavailable_but_help_and_part_free_design_work(
    tmp_path, monkeypatch, handler, missing
):
    if missing == "unset":
        monkeypatch.delenv("PRECIS_PCB_JLCPARTS")
    else:
        monkeypatch.setenv("PRECIS_PCB_JLCPARTS", str(tmp_path))
        if missing == "wrong file":
            (tmp_path / "cache.sqlite3").write_text("not sqlite", encoding="utf-8")
    docs = handler.host.documents()
    for operation in (
        lambda: catalog.part("C123"),
        lambda: catalog.with_mpn("abc"),
        lambda: catalog.in_package("0603"),
        lambda: catalog.footprint(docs, "C123"),
        lambda: catalog.put_footprint(docs, "C123", {}),
        lambda: catalog.refresh("C123"),
    ):
        with pytest.raises(catalog.Unavailable) as exc:
            operation()
        assert exc.value.code == "Unavailable"
        assert (
            exc.value.hint
            == "set PRECIS_PCB_JLCPARTS to the directory of your jlcparts download; see https://yaqwsx.github.io/jlcparts/"
        )
    parser = argparse.ArgumentParser()
    pcb.add_parser(parser.add_subparsers())
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["pcb", "--help"])
    assert exc.value.code == 0
    handler.put(
        id="empty-board", args={"components": [], "nets": [], "connections": []}
    )
    assert "empty-board" in handler.get().body


def _row(number):
    return dict(
        lcsc=number,
        pads=[{"number": "1", "x": 0, "y": 0, "w": 1, "h": 1}],
        pin_map={"1": "A"},
        courtyard={"bbox": [-1, -1, 1, 1]},
        centroid={"x": 0, "y": 0},
        holes=[],
        graphics=[],
        raw={"from": "supplier"},
        escape={"vias": []},
        kicad_mod="(footprint)",
        model_3d="part.step",
        source="fixture",
        fetched_at="2025-01-02T03:04:05+02:00",
    )


def test_catalogue_namespace_and_roundtrip(handler):
    docs = handler.host.documents()
    row = _row("C1234")
    catalog.put_footprint(docs, "C1234", row)
    assert docs.names() == ["pcb-catalog/footprints/c1234.json"]
    assert catalog.footprint(docs, "C1234") == row
    assert len(docs.versions(docs.names()[0])) == 1
    assert NAMESPACE.design_of(docs.names()[0]) is None
    with pytest.raises(BadInput, match="reserved"):
        handler.put(id="pcb-catalog", args={"components": []})
    docs.write_json("pcb-catalog/design.json", {}, expect=None)
    assert NAMESPACE.design_of("pcb-catalog/design.json") is None
    assert NAMESPACE.describe("pcb-catalog", docs.read) is None
    assert docs.thing("pcb-catalog") is None and not list_designs(docs)


@pytest.mark.parametrize("command", ["export-files", "convert-designs"])
def test_design_commands_skip_catalogue(tmp_path, command):
    source, dest = tmp_path / "source", tmp_path / "dest"
    docs = DirectoryStore(source, create=True)
    catalog.put_footprint(docs, "C1234", _row("C1234"))
    for local in ("design.json", "board.json"):
        docs.write_json("pcb-catalog/" + local, {}, expect=None)
    parser = argparse.ArgumentParser()
    pcb.add_parser(parser.add_subparsers())
    args = [str(dest)] if command == "export-files" else ["--to", str(dest)]
    pcb.run(parser.parse_args(["pcb", command, "--from", str(source), *args]))
    assert DirectoryStore(dest).names() == []


@pytest.mark.parametrize("directory", [False, True])
def test_load_footprints_continues_and_preserves_input(
    tmp_path, capsys, directory, monkeypatch
):
    rows = [
        _row("C1234"),
        dict(_row("C1234"), pads=[{}]),
        _row("../bad"),
        _row("C1235"),
    ]
    source = tmp_path / "export.jsonl"
    content = "\n".join(map(json.dumps, rows))
    source.write_text(content, encoding="utf-8")
    monkeypatch.delenv("PRECIS_PCB_JLCPARTS")
    if directory:
        dest = tmp_path / "dest"
        parser = argparse.ArgumentParser()
        pcb.add_parser(parser.add_subparsers())
        args = parser.parse_args(
            ["pcb", "load-footprints", "--from", str(source), "--to", str(dest)]
        )
        with pytest.raises(SystemExit) as exc:
            pcb.run(args)
        assert exc.value.code == 1
        store = DirectoryStore(dest)
    else:
        store = MemoryStore()
        assert load_footprints(content.splitlines(), store) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "PASS C1234" and lines[3] == "PASS C1235"
    assert lines[1].startswith("FAIL C1234: ") and lines[2].startswith("FAIL ../bad: ")
    assert source.read_text(encoding="utf-8") == content
    assert store.names() == [
        "pcb-catalog/footprints/c1234.json",
        "pcb-catalog/footprints/c1235.json",
    ]
    assert [store.read_json(n) for n in store.names()] == [rows[0], rows[3]]
    assert load_footprints([json.dumps(rows[0])], store) == 0
