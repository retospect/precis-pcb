"""gr523401: a finished run carries trace provenance without manual plumbing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from precis.errors import BadInput
from precis_geom import trace
from precis_geom.pcb import write_manifest
from precis_pcb.ingest.pcb_workspace import import_pcb_run
from tests.workspaces._script import load_script


def _run(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    mod = load_script(
        tmp_path,
        """\
from precis_geom.pcb import Board

def build():
    board = Board("auto-trace")
    board.part("U1", pins=["1"])
    board.hole(1, 1, drill=2, ring=3)
    return board
""",
    )
    with trace.run(work_root=tmp_path):
        write_manifest(mod.build(), out)
    return out


def test_local_run_import_automatically_attaches_trace(
    host, records, handler, design, tmp_path: Path
) -> None:
    out = _run(tmp_path)
    import_pcb_run(records, out, host=host)
    body = handler.get(id="auto-trace", view="frames", args={"refdes": "U1"}).body
    assert "pcb.Board.part" in body
    assert "main.py:" in body
    loaded = design("auto-trace")
    assert loaded.board["meta"]["generated"]["trace"]["root"]
    assert loaded.board["meta"]["generated"]["trace"]["run_job"] is None


def test_run_envelope_attaches_job_and_rejects_mix_before_writing(
    host, records, handler, design, tmp_path: Path
) -> None:
    out = _run(tmp_path)
    files = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}
    job = records.insert_ref(kind="job", slug=None, title="run", meta={})
    with pytest.raises(BadInput, match="cannot mix"):
        handler.put(id="bad", args={"run": files, "components": []})
    assert host.documents().thing("bad") is None
    handler.put(id="envelope", args={"run": files, "run_job": job.id})
    loaded = design("envelope")
    assert loaded.board["meta"]["generated"]["trace"]["run_job"] == job.id
    assert (
        "pcb.Board.part"
        in handler.get(id="envelope", view="frames", args={"refdes": "U1"}).body
    )


@pytest.mark.parametrize(
    "broken", ["missing", "invalid", "failed", "requests", "op", "symlink"]
)
def test_bad_run_refuses_before_board_mutation(
    host, records, tmp_path: Path, broken: str
) -> None:
    out = _run(tmp_path)
    if broken == "missing":
        (out / "trace.json").unlink()
    elif broken == "invalid":
        (out / "trace.json").write_text("{}", encoding="utf-8")
    elif broken == "symlink":
        source = out / "trace.json"
        source.rename(tmp_path / "trace.json")
        source.symlink_to(tmp_path / "trace.json")
    else:
        path = out / "manifest.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        if broken == "failed":
            doc["status"] = "failed"
        elif broken == "requests":
            doc["requests"] = [{"kind": "place"}]
        else:
            doc["board"]["op"] = "move"
        path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(BadInput):
        import_pcb_run(records, out, host=host)
    assert host.documents().thing("auto-trace") is None
