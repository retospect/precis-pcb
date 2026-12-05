"""Slim advertised MCP schema for put/edit/search (docs/backlog/mcp-verb-schema-diet.md).

Pins, over the real FastMCP ``call_tool`` path (not the Python functions):

- the advertised schema stays small (ratchet);
- a moved kwarg passed at top level still works and carries a deprecation
  note (FastMCP's default arg model would silently drop it);
- the same kwarg inside ``args`` works with no note;
- an unknown key is a ``BadInput`` listing the kind's accepted keys with
  types/defaults and a ``next:`` skill pointer.
"""

from __future__ import annotations

import asyncio
import functools
import importlib
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from mcp.types import CallToolResult

from precis import server
from precis.tools import core as tools_core
from precis.tools.mcp_slim import make_slim_verb

pytestmark = pytest.mark.usefixtures("profile_server")


@pytest.fixture(scope="module")
def profile_server() -> Iterator[ModuleType]:
    """The typed profile (the seven verb tools) for this module. Tool
    registration runs when ``precis.server`` is imported, so the module is
    reloaded under the pinned profile and again afterwards. A copy of the
    fixture in precis-mcp's ``tests/test_token_budget.py``."""
    patch = pytest.MonkeyPatch()
    try:
        with patch.context() as pinned:
            pinned.setenv("PRECIS_MCP_PROFILE", "typed")
            yield importlib.reload(server)
    finally:
        importlib.reload(server)


def _text(result: Any) -> str:
    if isinstance(result, CallToolResult):
        return "".join(getattr(b, "text", "") for b in result.content)
    if isinstance(result, tuple):  # (content, structured)
        result = result[0]
    if isinstance(result, list):
        return "".join(getattr(b, "text", "") for b in result)
    return str(result)


@pytest.fixture
def mcp_runtime(runtime_with_store: Any) -> Iterator[None]:
    saved = (server._runtime, tools_core._runtime)
    server._runtime = runtime_with_store
    tools_core._runtime = runtime_with_store
    try:
        yield
    finally:
        server._runtime, tools_core._runtime = saved


def _call(name: str, arguments: dict[str, Any]) -> str:
    return _text(asyncio.run(server.mcp.call_tool(name, arguments)))


def _recording_slim(seen: list[dict[str, Any]]) -> Any:

    @functools.wraps(tools_core.put)
    def recorder(**kw: Any) -> str:
        seen.append(kw)
        return "ok"

    return make_slim_verb("put", recorder)


def test_pcb_import_epro_source_in_args_reaches_handler(
    mcp_runtime: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gr496397: ``source`` is a core.put name but pcb takes it in args=."""
    from precis_pcb.handler import PcbHandler

    got: dict[str, Any] = {}

    def fake(self: Any, slug: str, args: dict[str, Any]) -> str:
        got.update(args)
        return "imported"

    monkeypatch.setattr(PcbHandler, "_op_import_epro", fake)
    out = _call(
        "put",
        {
            "kind": "pcb",
            "id": "copy-c",
            "args": {"op": "import_epro", "source": "export:board-b"},
        },
    )
    assert "does not accept" not in out, out
    assert got.get("source") == "export:board-b"


def test_pcb_pins_source_in_args_reaches_handler(
    mcp_runtime: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from precis_pcb import handler as pcb_mod

    got: dict[str, Any] = {}

    def fake(self: Any, ref: Any, args: dict[str, Any]) -> str:
        got.update(args)
        return "pinned"

    monkeypatch.setattr(pcb_mod, "resolve_live_slug_ref", lambda *a, **k: object())
    monkeypatch.setattr(pcb_mod.PcbHandler, "_op_pins", fake)
    out = _call(
        "put",
        {"kind": "pcb", "id": "b", "args": {"op": "pins", "source": "datasheet:x"}},
    )
    assert "does not accept" not in out, out
    assert got.get("source") == "datasheet:x"


def test_handler_declared_args_key_is_still_lifted(mcp_runtime: None) -> None:
    seen: list[dict[str, Any]] = []
    _recording_slim(seen)(kind="material", id="m1", args={"source": "paper:x"})
    assert seen[0].get("source") == "paper:x"
    # a key the handler does not declare stays in args
    seen.clear()
    _recording_slim(seen)(kind="pcb", id="b", args={"op": "pins", "source": "s"})
    assert "source" not in seen[0]
    assert seen[0]["args"]["source"] == "s"
