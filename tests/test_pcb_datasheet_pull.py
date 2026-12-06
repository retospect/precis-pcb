"""Datasheet pull requests, retry decisions and linked sheets on a PCB."""

from __future__ import annotations

from typing import Any

import pytest

from precis.vendor import catalog
from precis.vendor import datasheets as pcb_datasheets
from precis.workers.job_types import datasheet_pull as dp


@pytest.fixture(autouse=True)
def corpus_root(monkeypatch, tmp_path):
    """Every successful pull moves the PDF into the corpus (gr519912);
    keep that write inside the test sandbox, not ``~/work/corpus``."""
    monkeypatch.setattr(dp, "corpus_roots_from_env", lambda: (tmp_path,))
    return tmp_path


def _design(*parts: str | None) -> dict[str, Any]:
    comps = []
    for i, part in enumerate(parts, start=1):
        c: dict[str, Any] = {
            "refdes": f"R{i}",
            "label": "res",
            "footprint": "0402",
            "x": 10.0 + 3 * i,
            "y": 10.0,
            "pins": [{"name": "1"}, {"name": "2"}],
        }
        if part is not None:
            c["part"] = part
        comps.append(c)
    # gr524240: a partless component's `footprint` names a row this board
    # carries — author the '0402' every component above references.
    return {
        "components": comps,
        "footprints": [
            {
                "name": "0402",
                "pads": [
                    {
                        "pin": "1",
                        "shape": "rect",
                        "x": -0.5,
                        "y": 0.0,
                        "w": 0.8,
                        "h": 0.9,
                    },
                    {
                        "pin": "2",
                        "shape": "rect",
                        "x": 0.5,
                        "y": 0.0,
                        "w": 0.8,
                        "h": 0.9,
                    },
                ],
            }
        ],
    }


def _catalog_row(n: int, url: str | None) -> dict[str, Any]:
    row = catalog.normalize_jlcparts_row(
        {
            "lcsc": n,
            "manufacturer": "Acme",
            "mfr_part": f"ACME{n}",
            "description": "10k 0402 resistor",
            "basic": 1,
            "stock": 100,
            "package": "0402",
            "datasheet": url,
        }
    )
    assert row is not None
    return row


class _FakeJlc:
    def __init__(
        self, *, available: bool, row: Any = None, exc: Exception | None = None
    ):
        self.available = available
        self._row = row
        self._exc = exc
        self.calls: list[str] = []

    def component_info(self, lcsc: str) -> Any:
        self.calls.append(lcsc)
        if self._exc is not None:
            raise self._exc
        return self._row


@pytest.fixture
def no_jlc(monkeypatch):
    fake = _FakeJlc(available=False)
    monkeypatch.setattr(dp, "_jlc_client", lambda store: fake)
    return fake


def _jobs(host):
    return [
        (job["params"]["lcsc"], job["idem_key"])
        for job in host.jobs.queued
        if job["job_type"] == "datasheet_pull"
    ]


# ── trigger ──────────────────────────────────────────────────────────


def test_put_enqueues_one_pull_per_c_number_and_a_reput_none(handler, host):
    resp = handler.put(id="b1", args=_design("C25900", "C1525", "C25900"))
    assert "2 datasheet pull(s) queued" in resp.body
    assert _jobs(host) == [
        ("C1525", "datasheet_pull:C1525"),
        ("C25900", "datasheet_pull:C25900"),
    ]
    again = handler.put(id="b1", args=_design("C25900", "C1525", "C25900"))
    assert "datasheet pull" not in again.body
    assert len(_jobs(host)) == 2


def test_component_without_c_number_enqueues_nothing(handler, host):
    resp = handler.put(id="b2", args=_design(None, None))
    assert "datasheet pull" not in resp.body
    assert _jobs(host) == []


def test_recorded_attempt_or_linked_datasheet_is_not_pending(
    handler, records, no_jlc, pending_pulls
):
    resp = handler.put(id="b3", args=_design("C25900"))
    assert "1 datasheet pull(s) queued" in resp.body
    assert pending_pulls("b3") == ["C25900"]
    dp.pull(records, "C25900")  # no creds, no row: recorded no_url
    assert pending_pulls("b3") == []
    # force re-queues a FAILED pull only
    assert pending_pulls("b3", force=True) == ["C25900"]


def test_link_known_links_a_sheet_the_store_already_has(
    handler, records, seed_parts, import_edit, pending_pulls
):
    """``link_known`` (the import-time half of family sharing — the epro
    importer calls it): an existing datasheet ref — matched by
    ``meta.part_lcsc`` or by the catalog part's own ``datasheet_url`` —
    gains a ``datasheet-of`` link per C-number with NO fetch and NO
    ingest, so an imported board whose sheet was already pulled once is
    covered without a second copy."""
    seed_parts([_catalog_row(25900, "https://x.test/fam.pdf")])
    handler.put(id="b5", args=_design("C25900"))
    # the family sheet exists only as the pulled ref — no second fetch
    ds = records.insert_ref(kind="datasheet", slug="ds-fam", title="fam")
    records.update_ref(ds.id, meta_patch={"source_url": "https://x.test/fam.pdf"})
    assert import_edit("b5").link_known() == 1
    assert import_edit("b5").part_datasheet_states(["C25900"])["C25900"][
        "datasheet"
    ] == (
        ds.id,
        "ds-fam",
    )
    assert pending_pulls("b5") == []
    # idempotent — a second link_known adds nothing
    assert import_edit("b5").link_known() == 0
    # … and the meta.part_lcsc path covers a sheet pulled under this C-no
    ds2 = records.insert_ref(kind="datasheet", slug="ds-own", title="own")
    records.update_ref(ds2.id, meta_patch={"part_lcsc": "C25900"})
    assert import_edit("b5").link_known() == 0  # already linked
    # a NEW part on the board with only meta.part_lcsc coverage
    seed_parts([_catalog_row(1525, None)])
    handler.put(id="b5", args=_design("C25900", "C1525"))
    ds3 = records.insert_ref(kind="datasheet", slug="ds-1525", title="1525")
    records.update_ref(ds3.id, meta_patch={"part_lcsc": "C1525"})
    assert import_edit("b5").link_known() == 1
    assert import_edit("b5").part_datasheet_states(["C1525"])["C1525"]["datasheet"] == (
        ds3.id,
        "ds-1525",
    )


def test_op_datasheets_force_requeues_failed_pull(handler, records, no_jlc):
    dp.pull(records, "C25900")  # a failed attempt predates this design
    handler.put(id="b4", args=_design("C25900"))
    plain = handler.put(id="b4", args={"op": "datasheets"})
    assert "0 datasheet pull(s) queued" in plain.body
    forced = handler.put(id="b4", args={"op": "datasheets", "force": True})
    assert "1 datasheet pull(s) queued" in forced.body


def test_bom_export_lists_datasheet_state(handler, tmp_path):
    handler.put(id="b5", args=_design("C25900"))
    out = handler.get(id="b5", view="bom", args={"dir": str(tmp_path)})
    assert "C25900: queued" in out.body


def test_transient_failures_retry_after_a_day_permanent_ones_do_not(
    handler, records, seed_parts, pending_pulls
):
    from datetime import UTC, datetime, timedelta

    handler.put(id="b6", args=_design("C1111", "C2222", "C3333"))
    old = (datetime.now(UTC) - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    seed_parts([_catalog_row(n, None) for n in (1111, 2222, 3333)])
    for lcsc, reason, at in (
        ("C1111", "http_503", old),
        ("C2222", "not_pdf", old),
        ("C3333", "jlc_api_error:500", fresh),
    ):
        pid = records.ensure_part_ref(lcsc)
        records.update_ref(
            pid,
            meta_patch={
                "datasheet_pull": {"status": "failed", "reason": reason, "at": at}
            },
        )
    assert pending_pulls("b6") == ["C1111"]
    assert pending_pulls("b6", force=True) == [
        "C1111",
        "C2222",
        "C3333",
    ]
    for r in ("http_429", "fetch_error:ReadError", "fetch_timeout", "jlc_api_error:X"):
        assert pcb_datasheets.is_transient(r)
    for r in ("no_url", "http_404", "too_large", "fetch_refused", "ingest_empty"):
        assert not pcb_datasheets.is_transient(r)
