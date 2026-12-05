"""Tests for ``workers/card_describe.py`` (gr497688 S1).

DB-backed via the ``store``/``hub`` fixtures with an injected fake LLM
client (``.complete`` shape only) — no network, no real model, and the
worker never touches an embedder.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from precis.dispatch import Hub
from precis.workers.card_describe import run_card_describe_pass
from precis_pcb.handler import PcbHandler

_DESC = (
    "A palladium oxide slab with in-plane periodicity, likely a model "
    "catalyst surface for oxidation chemistry studies."
)


class _FakeClient:
    """Records calls; answers with a fixed description wrapped as the
    ``{"description": …}`` JSON object the contract demands (gr543828 —
    a compliant reply, so the describe path parses it). A test that
    needs raw wire text — the parse-shape cases — uses ``_RawClient``."""

    def __init__(self, text: str = _DESC) -> None:
        self.text = text
        self.calls: list[list[dict[str, str]]] = []

    def _result(self) -> Any:
        return SimpleNamespace(
            text=json.dumps({"description": self.text}),
            data={"description": self.text},
            model="fake-sonnet",
            total_tokens=5,
        )

    def complete(self, messages: list[dict[str, str]]) -> Any:
        self.calls.append(messages)
        return self._result()


def _desc_chunks(store: Any, ref_id: int) -> list[tuple[int, str, dict]]:
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT chunk_id, text, meta FROM chunks "
            "WHERE ref_id = %s AND chunk_kind = 'card_description'",
            (ref_id,),
        ).fetchall()
    return [(int(r[0]), str(r[1]), dict(r[2])) for r in rows]


_PCB_DESIGN = {
    "components": [
        {"refdes": "U1", "label": "ewod driver", "pins": [{"name": "1"}]},
        {"refdes": "J1", "label": "conn", "pins": [{"name": "1"}]},
    ],
    "nets": [{"name": "VHV"}, {"name": "GND"}],
}


def _put_pcb(store: Any, slug: str = "b1") -> int:
    PcbHandler(hub=Hub(store=store)).put(id=slug, args=dict(_PCB_DESIGN))
    ref = store.get_ref(kind="pcb", id=slug)
    assert ref is not None
    return int(ref.id)


def test_pcb_description_lifecycle_and_search(store: Any) -> None:
    ref_id = _put_pcb(store)
    client = _FakeClient(
        "A two-part board pairing an EWOD high-voltage driver with a "
        "connector, plausibly an electrowetting electrode controller."
    )
    r = run_card_describe_pass(store, client=client, batch_size=10)
    assert (r["claimed"], r["ok"], r["failed"]) == (1, 1, 0)
    assert len(_desc_chunks(store, ref_id)) == 1

    r = run_card_describe_pass(store, client=_FakeClient(), batch_size=10)
    assert r["claimed"] == 0

    res = PcbHandler(hub=Hub(store=store)).search(q="electrowetting", mode="lexical")
    assert "b1" in res.body

    # a put that changes the design re-mints the card -> regen
    PcbHandler(hub=Hub(store=store)).put(
        id="b1",
        args={
            "components": [
                {"refdes": "U1", "label": "ewod driver", "pins": [{"name": "1"}]},
                {"refdes": "J1", "label": "conn", "pins": [{"name": "1"}]},
                {"refdes": "C1", "label": "100nF", "pins": [{"name": "1"}]},
            ],
            "nets": [{"name": "VHV"}, {"name": "GND"}],
        },
    )
    r = run_card_describe_pass(store, client=_FakeClient(), batch_size=10)
    assert r["claimed"] == 1
    assert len(_desc_chunks(store, ref_id)) == 1
