"""Dark-factory step 3 (td542093): plan gate evaluators and the release
record that feeds ``sha-in-prod`` / ``tests-green``."""

from __future__ import annotations

from typing import Any

import pytest

from precis import settings as psettings
from precis.plans import gates
from precis.plans.gates import GateVerdict, evaluate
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


def _pcb(store: Store, slug: str = "gate-board") -> int:
    """A two-part design with a board row (U1, R1; nets VCC/GND)."""
    ref, _created, _counts = store.pcb_apply(
        slug=slug,
        title=slug,
        components=[
            {"refdes": "U1", "label": "MCU", "pins": [{"name": "1"}, {"name": "2"}]},
            {"refdes": "R1", "label": "R", "pins": [{"name": "1"}, {"name": "2"}]},
        ],
        nets=[{"name": "VCC"}, {"name": "GND"}],
        connections=[
            {"net": "VCC", "refdes": "U1", "pin": "1"},
            {"net": "VCC", "refdes": "R1", "pin": "1"},
            {"net": "GND", "refdes": "U1", "pin": "2"},
            {"net": "GND", "refdes": "R1", "pin": "2"},
        ],
    )
    store.pcb_ensure_board(int(ref.id))
    return int(ref.id)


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
    board_id = store.pcb_ensure_board(ref_id)
    ran = check_run.record_run(
        store, board_id, findings, False, "routed", record=True, claimed_phase=None
    )
    assert ran.run_id is not None
    return ran.run_id


def _drc(board: object) -> dict[str, Any]:
    return {"kind": "drc-clean", "args": {"board": board}}


def test_drc_clean_closed_with_no_run(store: Store) -> None:
    ref_id = _pcb(store)
    res = evaluate(store, _drc(f"pb{ref_id}"), todo_id=1)
    assert res == GateVerdict(False, f"no DRC run yet on pb{ref_id}")


def test_drc_clean_closed_with_the_error_count(store: Store) -> None:
    ref_id = _pcb(store)
    run = _review_run(store, ref_id, "error", "error", "warn")
    res = evaluate(store, _drc(f"pb{ref_id}"), todo_id=1)
    assert not res.open
    assert res.why == f"2 DRC error(s) on pb{ref_id} (run {run[:12]})"


def test_drc_clean_open_when_newest_run_has_no_error(store: Store) -> None:
    ref_id = _pcb(store)
    _review_run(store, ref_id, "error")
    run = _review_run(store, ref_id, "warn")
    res = evaluate(store, _drc(f"pb{ref_id}"), todo_id=1)
    assert res.open, res.why
    assert res.why == f"DRC clean on pb{ref_id} (run {run[:12]}, 1 warning(s))"
    # A clean run (zero findings) is a verdict too, and the newest wins.
    _review_run(store, ref_id, "error")
    assert not evaluate(store, _drc(f"pb{ref_id}"), todo_id=1).open
    _review_run(store, ref_id)
    assert evaluate(store, _drc(f"pb{ref_id}"), todo_id=1).open


def test_drc_clean_closed_when_the_design_changed_since(store: Store) -> None:
    ref_id = _pcb(store)
    run = _review_run(store, ref_id)
    assert evaluate(store, _drc(f"pb{ref_id}"), todo_id=1).open
    assert store.pcb_set_placement(ref_id, {"U1": (5.0, 7.0)}) == 1
    res = evaluate(store, _drc(f"pb{ref_id}"), todo_id=1)
    assert not res.open
    assert (
        res.why == f"pb{ref_id} changed since DRC run {run[:12]}; the check must re-run"
    )


@pytest.mark.parametrize("spell", ["slug", "pcb:slug", "handle", "id"])
def test_drc_clean_resolves_board_spellings(store: Store, spell: str) -> None:
    ref_id = _pcb(store, slug="spelled")
    _review_run(store, ref_id)
    board = {
        "slug": "spelled",
        "pcb:slug": "pcb:spelled",
        "handle": f"PB{ref_id}",
        "id": str(ref_id),
    }[spell]
    res = evaluate(store, _drc(board), todo_id=1)
    assert res.open, res.why
    assert f"pb{ref_id}" in res.why


@pytest.mark.parametrize("board", [None, "", "  ", 7, "pcb:"])
def test_drc_clean_bad_args_close(store: Store, board: object) -> None:
    res = evaluate(store, _drc(board), todo_id=1)
    assert not res.open and res.why.startswith("drc-clean")
