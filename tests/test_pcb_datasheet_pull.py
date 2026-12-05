"""Datasheet auto-pull: the trigger in ``put(kind='pcb')``, the
``datasheet_pull`` job, and the read side on ``get(kind='part')``.

Network is faked at two seams: ``datasheet_pull._jlc_client`` (the JLC API)
and ``datasheet_pull.safe_stream`` (the download). The one test that does NOT
fake the download — the private-address refusal — never leaves the process:
the SSRF backend refuses the loopback address before any connect. The Marker
ingest is faked (``datasheet_pull._ingest``); the real one is the inbox path's
``precis_add``.
"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from typing import Any

import pytest

from precis.dispatch import Hub
from precis.vendor import catalog
from precis.vendor import datasheets as pcb_datasheets
from precis.workers.job_types import datasheet_pull as dp
from precis_pcb.handler import PcbHandler

_PDF = b"%PDF-1.7\n" + b"datasheet body " * 50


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


@pytest.fixture
def pcb(store):
    return PcbHandler(hub=Hub(store=store))


def _jobs(store, job_type: str = "datasheet_pull") -> list[tuple[str, str]]:
    with store.pool.connection() as conn:
        return [
            (r[0], r[1])
            for r in conn.execute(
                "SELECT meta->'params'->>'lcsc', meta->>'idem_key' FROM refs "
                "WHERE kind = 'job' AND meta->>'job_type' = %s ORDER BY ref_id",
                (job_type,),
            ).fetchall()
        ]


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


class _FakeResp:
    def __init__(
        self, body: bytes, status: int = 200, url: str = "https://x.test/a.pdf"
    ):
        self.status_code = status
        self.headers: dict[str, str] = {}
        self.url = url
        self._body = body

    def iter_bytes(self, chunk_size: int = 0):
        for i in range(0, len(self._body), 1000):
            yield self._body[i : i + 1000]


@pytest.fixture
def serve(monkeypatch):
    """Make the download return ``body`` (and record the URLs asked for)."""
    asked: list[str] = []
    state: dict[str, Any] = {"body": _PDF, "status": 200}

    @contextmanager
    def fake_stream(client, method, url, /, **kw):
        asked.append(url)
        resp = _FakeResp(state["body"], state["status"], url)
        if state.get("ctype"):
            resp.headers["Content-Type"] = state["ctype"]
        yield resp

    monkeypatch.setattr(dp, "safe_stream", fake_stream)
    state["asked"] = asked
    return state


@pytest.fixture
def fake_ingest(monkeypatch, store, request):
    """Stand-in for the Marker ingest: mints a datasheet ref carrying the
    one ``pdf_sha256`` identifier the real ingest writes."""
    calls: list[str] = []
    write_chunks = not getattr(request, "param", False)

    def _ingest(st, path, *, slug_hint=None):
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        calls.append(sha)
        ref = st.insert_ref(kind="datasheet", slug=f"ds-{sha[:8]}", title="A datasheet")
        with st.pool.connection() as conn:
            conn.execute(
                "INSERT INTO ref_identifiers (id_kind, id_value, ref_id, source) "
                "VALUES ('pdf_sha256', %s, %s, 'test')",
                (sha, ref.id),
            )
            if write_chunks:
                conn.execute(
                    "INSERT INTO chunks (ref_id, ord, chunk_kind, text, meta) "
                    "VALUES (%s, 0, 'paragraph', 'body', '{}'::jsonb)",
                    (ref.id,),
                )
            conn.commit()
        return ref.id, True

    monkeypatch.setattr(dp, "_ingest", _ingest)
    return calls


# ── trigger ──────────────────────────────────────────────────────────


def test_put_enqueues_one_pull_per_c_number_and_a_reput_none(pcb, store):
    resp = pcb.put(id="b1", args=_design("C25900", "C1525", "C25900"))
    assert "2 datasheet pull(s) queued" in resp.body
    assert _jobs(store) == [
        ("C1525", "datasheet_pull:C1525"),
        ("C25900", "datasheet_pull:C25900"),
    ]
    again = pcb.put(id="b1", args=_design("C25900", "C1525", "C25900"))
    assert "datasheet pull" not in again.body
    assert len(_jobs(store)) == 2


def test_component_without_c_number_enqueues_nothing(pcb, store):
    resp = pcb.put(id="b2", args=_design(None, None))
    assert "datasheet pull" not in resp.body
    assert _jobs(store) == []


def test_recorded_attempt_or_linked_datasheet_is_not_pending(
    pcb, store, no_jlc, fake_ingest, serve
):
    resp = pcb.put(id="b3", args=_design("C25900"))
    assert "1 datasheet pull(s) queued" in resp.body
    ref = store.get_ref(kind="pcb", id="b3")
    assert pcb_datasheets.pending_lcscs(store, ref.id) == ["C25900"]
    dp.pull(store, "C25900")  # no creds, no row: recorded no_url
    assert pcb_datasheets.pending_lcscs(store, ref.id) == []
    # force re-queues a FAILED pull only
    assert pcb_datasheets.pending_lcscs(store, ref.id, force=True) == ["C25900"]


def test_link_known_links_a_sheet_the_store_already_has(pcb, store):
    """``link_known`` (the import-time half of family sharing — the epro
    importer calls it): an existing datasheet ref — matched by
    ``meta.part_lcsc`` or by the catalog part's own ``datasheet_url`` —
    gains a ``datasheet-of`` link per C-number with NO fetch and NO
    ingest, so an imported board whose sheet was already pulled once is
    covered without a second copy."""
    store.parts_import([_catalog_row(25900, "https://x.test/fam.pdf")])
    pcb.put(id="b5", args=_design("C25900"))
    ref = store.get_ref(kind="pcb", id="b5")
    assert ref is not None
    # the family sheet exists only as the pulled ref — no second fetch
    ds = store.insert_ref(kind="datasheet", slug="ds-fam", title="fam")
    store.update_ref(ds.id, meta_patch={"source_url": "https://x.test/fam.pdf"})
    assert pcb_datasheets.link_known(store, ref.id) == 1
    assert pcb_datasheets.datasheet_state(store, "C25900")["datasheet"] == (
        ds.id,
        "ds-fam",
    )
    assert pcb_datasheets.pending_lcscs(store, ref.id) == []
    # idempotent — a second link_known adds nothing
    assert pcb_datasheets.link_known(store, ref.id) == 0
    # … and the meta.part_lcsc path covers a sheet pulled under this C-no
    ds2 = store.insert_ref(kind="datasheet", slug="ds-own", title="own")
    store.update_ref(ds2.id, meta_patch={"part_lcsc": "C25900"})
    assert pcb_datasheets.link_known(store, ref.id) == 0  # already linked
    # a NEW part on the board with only meta.part_lcsc coverage
    store.parts_import([_catalog_row(1525, None)])
    pcb.put(id="b5", args=_design("C25900", "C1525"))
    ds3 = store.insert_ref(kind="datasheet", slug="ds-1525", title="1525")
    store.update_ref(ds3.id, meta_patch={"part_lcsc": "C1525"})
    assert pcb_datasheets.link_known(store, ref.id) == 1
    assert pcb_datasheets.datasheet_state(store, "C1525")["datasheet"] == (
        ds3.id,
        "ds-1525",
    )


def test_op_datasheets_force_requeues_failed_pull(pcb, store, no_jlc):
    pcb.put(id="b4", args=_design("C25900"))
    dp.pull(store, "C25900")
    with store.pool.connection() as conn:  # the first job is terminal now
        conn.execute(
            'UPDATE refs SET meta = meta || \'{"idem_key": "done"}\' '
            "WHERE kind = 'job' AND meta->>'idem_key' = 'datasheet_pull:C25900'"
        )
        conn.commit()
    plain = pcb.put(id="b4", args={"op": "datasheets"})
    assert "0 datasheet pull(s) queued" in plain.body
    forced = pcb.put(id="b4", args={"op": "datasheets", "force": True})
    assert "1 datasheet pull(s) queued" in forced.body


def test_bom_export_lists_datasheet_state(pcb, store, no_jlc, tmp_path):
    pcb.put(id="b5", args=_design("C25900"))
    out = pcb.get(id="b5", view="bom", args={"dir": str(tmp_path)})
    assert "C25900: queued" in out.body


def test_transient_failures_retry_after_a_day_permanent_ones_do_not(pcb, store):
    from datetime import UTC, datetime, timedelta

    pcb.put(id="b6", args=_design("C1111", "C2222", "C3333"))
    ref = store.get_ref(kind="pcb", id="b6")
    old = (datetime.now(UTC) - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.parts_import([_catalog_row(n, None) for n in (1111, 2222, 3333)])
    for lcsc, reason, at in (
        ("C1111", "http_503", old),
        ("C2222", "not_pdf", old),
        ("C3333", "jlc_api_error:500", fresh),
    ):
        pid = store.ensure_part_ref(lcsc)
        store.update_ref(
            pid,
            meta_patch={
                "datasheet_pull": {"status": "failed", "reason": reason, "at": at}
            },
        )
    assert pcb_datasheets.pending_lcscs(store, ref.id) == ["C1111"]
    assert pcb_datasheets.pending_lcscs(store, ref.id, force=True) == [
        "C1111",
        "C2222",
        "C3333",
    ]
    for r in ("http_429", "fetch_error:ReadError", "fetch_timeout", "jlc_api_error:X"):
        assert pcb_datasheets.is_transient(r)
    for r in ("no_url", "http_404", "too_large", "fetch_refused", "ingest_empty"):
        assert not pcb_datasheets.is_transient(r)
