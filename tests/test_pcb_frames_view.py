"""gr521596 slice 2 — ``view='frames'``: a board's construction-trace
asks against the run's stored ``ws_trace`` doc and the entity
``meta.frame`` bindings the batch carries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from precis.errors import BadInput, NotFound
from precis_geom import trace, trace_schema
from precis_geom.pcb import Board
from tests.workspaces._script import load_script


def _traced_batch(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any], Board]:
    """A real traced run → ``(trace doc, batch, board)`` — the batch's
    maker stamps land on the rows as ``frame`` keys."""
    with trace.run(work_root=tmp_path) as tr:
        board = Board("frames-board")
        u1 = board.part("U1", pins=["1"])
        u2 = board.part("U2", pins=["1"])
        u1["1"].etype("bidi", fmax_hz=0.0, assume="fixture pin")
        u2["1"].etype("bidi", fmax_hz=0.0, assume="fixture pin")
        vcc = board.wire(u1["1"], u2["1"], name="VCC")
        board.hole(1, 1, drill=2.0, ring=3.0)
        doc = tr.dump()
    batch = board.to_batch()
    assert batch["components"][0]["frame"] == u1.maker
    # U2 deliberately unbound — the "no maker" answer.
    batch["components"][1].pop("frame")
    assert batch["nets"][0]["frame"] == vcc.maker
    return doc, batch, board


def _put_traced(handler, records, tmp_path: Path) -> dict[str, Any]:
    doc, batch, _board = _traced_batch(tmp_path)
    job = records.insert_ref(kind="job", slug=None, title="ws run", meta={})
    handler.put(
        id="tb",
        args={**batch, "trace": trace_schema.dumps(doc), "run_job": int(job.id)},
    )
    return doc


def test_net_answers_its_maker_chain(handler, records, tmp_path: Path) -> None:
    _put_traced(handler, records, tmp_path)
    body = handler.get(id="tb", view="frames", args={"net": "VCC"}).body
    assert "pcb.Board.net" in body
    assert "made 1 nets" in body


def test_frame_card_names_bound_entities(handler, records, tmp_path: Path) -> None:
    doc = _put_traced(handler, records, tmp_path)
    part_frame = next(f for f in doc["frames"] if f.get("made") == {"parts": 1})
    body = handler.get(id="tb", view="frames", args={"frame": part_frame["key"]}).body
    assert "selector: frame:" in body
    assert "U1" in body


def test_frame_ask_accepts_a_maker_id(handler, records, tmp_path: Path) -> None:
    doc = _put_traced(handler, records, tmp_path)
    part_frame = next(f for f in doc["frames"] if f.get("made") == {"parts": 1})
    body = handler.get(
        id="tb", view="frames", args={"frame": int(part_frame["id"])}
    ).body
    assert "selector: frame:" in body


def test_unbound_entity_says_no_maker(handler, records, tmp_path: Path) -> None:
    _put_traced(handler, records, tmp_path)
    body = handler.get(id="tb", view="frames", args={"refdes": "U2"}).body
    assert "no maker" in body


def test_unknown_refdes_is_not_found(handler, records, tmp_path: Path) -> None:
    _put_traced(handler, records, tmp_path)
    with pytest.raises(NotFound):
        handler.get(id="tb", view="frames", args={"refdes": "U99"})


def test_unknown_frame_refuses_with_top_keys(handler, records, tmp_path: Path) -> None:
    _put_traced(handler, records, tmp_path)
    with pytest.raises(BadInput, match="not in this board's trace") as exc:
        handler.get(id="tb", view="frames", args={"frame": "deadbeefdeadbeef"})
    assert exc.value.options


_E2E_SCRIPT = """\
import precis_geom.pcb as pcb


def build():
    b = pcb.Board("e2e")
    u1 = b.part("U1", pins=["1"])
    u2 = b.part("U2", pins=["1"])
    u1["1"].etype("bidi", fmax_hz=0.0, assume="fixture pin")
    u2["1"].etype("bidi", fmax_hz=0.0, assume="fixture pin")
    b.wire(u1["1"], u2["1"], name="VCC")
    return b
"""


def test_put_trace_binds_the_run_end_to_end(handler, design, tmp_path: Path) -> None:
    """gr521596 slice 3 — the producer: a board script run's trace lands
    via ``args['trace']`` (no run_job → the board's own chunks) and the
    rows' ``frame`` stamps the traced ``to_batch`` emits resolve to maker
    frames with the script line."""
    mod = load_script(tmp_path, _E2E_SCRIPT)
    with trace.run(work_root=tmp_path) as tr:
        board = mod.build()
        doc = tr.dump()
    handler.put(id="e2e", args={**board.to_batch(), "trace": trace_schema.dumps(doc)})
    gen = design("e2e").board["meta"]["generated"]
    assert gen.get("trace", {}).get("run_job") is None
    assert gen.get("trace", {}).get("root")
    body = handler.get(id="e2e", view="frames", args={"refdes": "U1"}).body
    assert "main.py:" in body
    assert "pcb.Board.part" in body
    assert "made 1 parts" in body


def test_card_subtree_sums_made_per_frame() -> None:
    """sub_made must SUM each subtree frame's made — the dict merge that
    keyed on entity type collapsed three children's parts to one."""
    from precis_pcb import frames as pcb_frames

    doc: dict[str, Any] = {
        "schema": 3,
        "frames": [
            {"id": 0, "key": "r", "qual": "run", "kind": "root", "parent": None},
            {"id": 1, "key": "a", "qual": "main.build", "kind": "user", "parent": "r"},
            *[
                {
                    "id": 2 + i,
                    "key": f"c{i}",
                    "qual": "pcb.Board.part",
                    "kind": "core",
                    "parent": "a",
                    "made": {"parts": 1},
                }
                for i in range(3)
            ],
        ],
    }
    body = pcb_frames.card(pcb_frames.Trace(doc), "a")
    assert "subtree 3" in body


def test_put_trace_refuses_a_payload_over_2mb(handler, host) -> None:
    batch = {
        "components": [{"refdes": "R1", "pins": [{"name": "1"}]}],
        "nets": [{"name": "VCC"}],
        "connections": [],
    }
    with pytest.raises(BadInput, match="byte") as exc:
        handler.put(id="big", args={**batch, "trace": " " * 2_000_001})
    assert exc.value.next and "omit" in str(exc.value.next)
    assert host.documents().thing("big") is None


def test_put_trace_clips_long_frame_text_fields(
    handler, design, tmp_path: Path
) -> None:

    doc, batch, _board = _traced_batch(tmp_path)
    fr = doc["frames"][1]
    fr["qual"] = "q" * 600
    fr["file"] = "f" * 600
    fr["src"] = "s" * 600
    fr["custom_note"] = "c" * 600
    handler.put(id="clip", args={**batch, "trace": trace_schema.dumps(doc)})
    stored = design("clip").trace
    assert stored is not None
    got = stored["frames"][1]
    for field in ("qual", "file", "src", "custom_note"):
        assert len(got[field]) == 500
        assert got[field].endswith("…")
    assert got["key"] == fr["key"]


@pytest.mark.parametrize("bad_key", [["k1"], {"k": 1}])
def test_put_trace_rejects_a_non_string_frame_key(handler, host, bad_key: Any) -> None:
    """An unhashable ``key`` surfaced as a raw TypeError out of
    ``loads`` — now a shape refusal, BadInput through ``put``."""
    frame = {
        "id": 0,
        "key": bad_key,
        "qual": "run",
        "file": "f",
        "line": 1,
        "occ": 0,
        "kind": "root",
        "line_in_def": 0,
        "src": None,
        "parent": None,
    }
    text = trace_schema.dumps({"schema": 3, "frames": [frame]})
    with pytest.raises(ValueError, match="key"):
        trace_schema.loads(text)
    batch = {
        "components": [{"refdes": "R1", "pins": [{"name": "1"}]}],
        "nets": [{"name": "VCC"}],
        "connections": [],
    }
    with pytest.raises(BadInput, match="key"):
        handler.put(id="badkey", args={**batch, "trace": text})
    assert host.documents().thing("badkey") is None


def test_put_trace_refusals(handler, host, tmp_path: Path) -> None:
    batch = {
        "components": [{"refdes": "R1", "pins": [{"name": "1"}]}],
        "nets": [{"name": "VCC"}],
        "connections": [],
    }
    with pytest.raises(BadInput, match="schema"):
        handler.put(id="bad", args={**batch, "trace": '{"schema": 9}'})
    assert host.documents().thing("bad") is None
    with pytest.raises(BadInput, match="without args\\['trace'\\]"):
        handler.put(id="bad", args={**batch, "run_job": 1})
    with pytest.raises(BadInput, match="not a job ref"):
        handler.put(
            id="bad",
            args={
                **batch,
                "trace": '{"schema": 3, "frames": []}',
                "run_job": 424242,
            },
        )
    with pytest.raises(BadInput, match="takes no 'trace'"):
        handler.put(id="bad", args={"op": "check", "trace": "{}"})
