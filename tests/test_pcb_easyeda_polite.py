"""EasyEDA politeness (gr492999): >=2 s spacing floor on every path, an
immediate 30-minute breaker on a 401/403, and refusal diagnostics. The
injected ``now``/``sleep``/``wall`` mean no real time passes."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

import httpx
import pytest

from precis.vendor._http import (
    reset_circuit,
)
from precis_pcb import easyeda


@pytest.fixture(autouse=True)
def _clean_circuits():
    reset_circuit()
    yield
    reset_circuit()


@dataclass
class FakeClock:
    t: float = 1000.0
    sleeps: list[float] = field(default_factory=list)

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def _resp(status, *, headers=None, text=None):
    return httpx.Response(
        status,
        headers=headers or {},
        text=text,
        request=httpx.Request("GET", "https://easyeda.test/api/x"),
    )


@pytest.mark.parametrize("injected", [False, True])
def test_single_and_injected_client_paths_both_space_calls(monkeypatch, injected):
    """fetch_component with and without a client goes through the same
    policy object, so back-to-back fetches are spaced on both paths."""
    clock = FakeClock()
    stamps: list[float] = []
    real = easyeda.with_backoff

    def fake_get(client, url, headers=None):
        stamps.append(clock.t)
        return _resp(404)

    monkeypatch.setattr("precis.utils.safe_fetch.safe_get", fake_get)
    monkeypatch.setattr(
        easyeda,
        "with_backoff",
        lambda send, **kw: real(send, sleep=clock.sleep, now=clock.now, **kw),
    )
    client = httpx.Client() if injected else None
    try:
        for part in ("C1", "C2", "C3"):
            easyeda.fetch_component(part, client=client)
    finally:
        if client:
            client.close()
    gaps = [b - a for a, b in pairwise(stamps)]
    assert len(gaps) == 2
    assert all(g >= 2.0 for g in gaps)
