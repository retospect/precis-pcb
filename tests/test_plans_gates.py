"""Dark-factory step 3 (td542093): plan gate evaluators and the release
record that feeds ``sha-in-prod`` / ``tests-green``."""

from __future__ import annotations

from typing import Any

import pytest

from precis import settings as psettings
from precis.plans import gates
from precis.plans.gates import evaluate
from precis.store import Store


@pytest.fixture(autouse=True)
def _fresh_settings_cache() -> None:
    psettings.invalidate()


REPO = "octo/precis-fixture"


def _fake_compare(
    monkeypatch: pytest.MonkeyPatch, status: str | int | Exception
) -> list[str]:
    """Stub the GitHub transport; returns the URLs requested."""
    from types import SimpleNamespace

    from precis.plans import pr_class

    calls: list[str] = []

    def get(url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        calls.append(url)
        if isinstance(status, Exception):
            raise status
        if isinstance(status, int):
            return SimpleNamespace(status_code=status, json=lambda: {})
        return SimpleNamespace(status_code=200, json=lambda: {"status": status})

    monkeypatch.setattr(pr_class, "_http_get", get)
    monkeypatch.setattr(pr_class, "_headers", lambda: {})
    return calls


@pytest.fixture(autouse=True)
def _github_down(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test reaches the real API; the ancestry fallback is unavailable
    unless a test installs its own ``_fake_compare``."""
    gates._ANCESTOR_CACHE.clear()
    monkeypatch.setattr(gates, "_breaker_until", 0.0)
    from precis.plans import pr_class

    monkeypatch.setattr(pr_class, "resolve_repo", lambda *a, **k: REPO)
    return _fake_compare(monkeypatch, OSError("network down"))


# ── drc-clean ─────────────────────────────────────────────────────


def _pcb(seed_board, slug: str = "gate-board") -> int:
    """A two-part design with a board row (U1, R1; nets VCC/GND)."""
    return seed_board(
        slug,
        dict(
            components=[
                {
                    "refdes": "U1",
                    "label": "MCU",
                    "pins": [{"name": "1"}, {"name": "2"}],
                },
                {"refdes": "R1", "label": "R", "pins": [{"name": "1"}, {"name": "2"}]},
            ],
            nets=[{"name": "VCC"}, {"name": "GND"}],
            connections=[
                {"net": "VCC", "refdes": "U1", "pin": "1"},
                {"net": "VCC", "refdes": "R1", "pin": "1"},
                {"net": "GND", "refdes": "U1", "pin": "2"},
                {"net": "GND", "refdes": "R1", "pin": "2"},
            ],
        ),
    )


def _review_run(store: Store, ref_id: int, *severities: str) -> str:
    """Record a DRC run the way pcb_review's check leg does
    (check_run.run(record=True) -> check_run.record_run -> the store write),
    one finding per severity."""
    from precis_pcb import check_run
    from precis_pcb.drc import DrcFinding

    findings = [
        DrcFinding(rule=f"rule{i}", severity=sev, where=f"U1.{i}", detail="x")
        for i, sev in enumerate(severities)
    ]
    board_id = ref_id
    ran = check_run.record_run(
        store, board_id, findings, False, "routed", record=True, claimed_phase=None
    )
    assert ran.run_id is not None
    return ran.run_id


def _drc(board: object) -> dict[str, Any]:
    return {"kind": "drc-clean", "args": {"board": board}}


@pytest.mark.parametrize("spell", ["slug", "pcb:slug", "handle", "id"])
@pytest.mark.usefixtures("host_hooks")
def test_drc_clean_resolves_board_spellings(
    records, seed_board, job_reader, spell: str
) -> None:
    ref_id = _pcb(seed_board, slug="spelled")
    _review_run(job_reader(ref_id), ref_id)
    board = {
        "slug": "spelled",
        "pcb:slug": "pcb:spelled",
        "handle": f"PB{ref_id}",
        "id": str(ref_id),
    }[spell]
    res = evaluate(records, _drc(board), todo_id=1)
    assert res.open, res.why
    assert f"pb{ref_id}" in res.why
