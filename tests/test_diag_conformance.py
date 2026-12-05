"""Adapter conformance of the pcb adapters: a real board-script failure
becomes a valid anchored Diag, and the pcb probes answer the probe contract.

The pcb cases of precis-mcp's ``tests/test_diag_conformance.py``, which
covers the adapters the core ships (cad, hex). ``ADAPTERS`` maps adapter
name to ``(fixture, error_code)``: the fixture ``tmp_path -> (RunResult,
trace_doc)`` runs the real failure path and adapts its manifest and trace.
``pcb-run-failure`` (gr522027): the builder stamps ``diag_code`` and
``diag_refs`` on its raises, so the run-failed Diag carries the domain's own
code and the entity refs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from precis_diag import (
    RunResult,
    Status,
    diag_from_dict,
    diag_to_dict,
    probe,
    render,
)
from precis_geom import out as geom_out
from precis_geom import trace_schema
from tests.workspaces._script import load_script

pytestmark = pytest.mark.filterwarnings("ignore")

#: ``build()`` reuses refdes ``U1`` — the second traced ``b.part``
#: raises ``PcbBuilderError`` carrying ``diag_refs``/``diag_code``,
#: which ``_error_entry`` serializes and the adapter folds into the
#: run-failed Diag (gr522027).
_PCB_SCRIPT = (
    "import precis_geom.pcb as pcb\n"
    "\n"
    "\n"
    "def build():\n"
    "    b = pcb.Board('x')\n"
    "    b.part('U1')\n"
    "    b.part('U1')\n"
)


def _pcb_run_failure(tmp_path: Path) -> tuple[RunResult, dict]:
    """A real board-script failure under ``out.run``: the stamped
    ``diag_refs``/``diag_code`` ride ``manifest.error`` into the
    run-failed Diag — ``pcb.builder-error`` with a ``part:`` ref."""
    import precis_geom.pcb as pcb
    from precis_pcb import diag as pcb_diag

    mod = load_script(tmp_path, _PCB_SCRIPT)
    out_dir = tmp_path / "out" / "x"
    with pytest.raises(pcb.PcbBuilderError), geom_out.run(out_dir, work_root=tmp_path):
        mod.build()
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    trace_doc = trace_schema.loads((out_dir / "trace.json").read_text(encoding="utf-8"))
    return (
        pcb_diag.failed_run_result(
            manifest, trace_doc, run=str(out_dir / "trace.json")
        ),
        trace_doc,
    )


#: name → ``(tmp_path -> (RunResult, trace_doc), expected error code)``.
ADAPTERS = {
    "pcb-run-failure": (_pcb_run_failure, "pcb.builder-error"),
}


# ── probes (S1c) ─────────────────────────────────────────────────────────
#
# ``PROBES`` maps adapter name → ``(tmp_path -> (callable, kind))``: the
# fixture drives the domain's real probe path and returns a zero-arg
# callable producing the ``{"count", "digest", "sample"}`` mapping plus
# the entity kind the digest must name. The contract every registered
# adapter meets: count + digest + sample, ``count == digest["count"]``,
# and a non-empty kind.


def _pcb_board() -> Any:
    """A tiny two-part board: U3 declares 3 pins, LED1 ties two nets."""
    import precis_geom.pcb as geom_pcb

    b = geom_pcb.Board("probe-demo")
    b.part("U3").declare(1, 2, 3)
    led = b.part("LED1")
    led.declare(1, 2)
    led[1].etype("passive", fmax_hz=0.0, assume="led anode")
    led[2].etype("passive", fmax_hz=0.0, assume="led cathode")
    b.net("LED_A").tie(led[1])
    b.net("LED_K").tie(led[2])
    return b


def _pcb_probe_pads(tmp_path: Path) -> tuple[Any, str]:
    """The real pcb path: ``pcb.local.probe`` resolves pads_of('U3')
    against the batch with no op run (gr522028)."""
    from precis_pcb import local as pcb_local

    board = _pcb_board()

    def run_probe() -> dict[str, Any]:
        return pcb_local.probe(board, "pads_of('U3')")

    return run_probe, "pads"


def _pcb_probe_nets(tmp_path: Path) -> tuple[Any, str]:
    from precis_pcb.probe import resolver_for

    board = _pcb_board()

    def run_probe() -> dict[str, Any]:
        return probe("nets:LED_*", resolver=resolver_for(board))

    return run_probe, "nets"


PROBES = {
    "pcb-net-pattern": (_pcb_probe_nets, "nets"),
    "pcb-pads-of": (_pcb_probe_pads, "pads"),
}


@pytest.mark.parametrize("name", sorted(PROBES))
def test_probe_returns_count_digest_sample(name: str, tmp_path: Path) -> None:
    """S1c conformance: every registered adapter's probe answers count +
    digest + sample; the digest's own count agrees and names its kind."""
    fixture, kind = PROBES[name]
    run_probe, expected_kind = fixture(tmp_path)
    result = run_probe()
    assert set(result) == {"count", "digest", "sample"}
    assert result["count"] == result["digest"]["count"]
    assert result["digest"]["kind"] == expected_kind
    assert result["digest"]["count"] > 0
    assert "ids" in result["digest"] or "bbox" in result["digest"]


@pytest.mark.parametrize("name", sorted(ADAPTERS))
def test_failure_yields_one_anchored_error(name: str, tmp_path: Path) -> None:
    """One error Diag whose ``frame_key`` and ``file:line`` match the
    error-marked frame in ``trace.json`` (gr522025; the record code is
    the adapter's own — gr522031's finding codes carry verbatim)."""
    fixture, code = ADAPTERS[name]
    rr, doc = fixture(tmp_path)
    assert isinstance(rr, RunResult)
    assert not rr.ok
    assert Path(rr.run).name == "trace.json"
    assert Path(rr.run).is_file()
    [d] = [d for d in rr.diags if d.status is Status.ERROR]
    assert d.code == code
    marked = [f for f in doc["frames"] if f.get("error")]
    assert len(marked) == 1
    f = marked[0]
    assert d.anchor.frame_key == f["key"]
    assert d.anchor.file == f["file"]
    assert d.anchor.line == f["line"]
    assert d.anchor.file == "main.py"


@pytest.mark.parametrize("name", sorted(ADAPTERS))
def test_diag_is_wire_valid(name: str, tmp_path: Path) -> None:
    """The Diag survives its own dict round trip and renders — the
    shape an MCP error path ships."""
    fixture, _code = ADAPTERS[name]
    rr, _doc = fixture(tmp_path)
    d = rr.diags[0]
    assert diag_from_dict(diag_to_dict(d)) == d
    text = render(rr.diags)
    assert d.message in text
    assert f"frame {d.anchor.frame_key}" in text
