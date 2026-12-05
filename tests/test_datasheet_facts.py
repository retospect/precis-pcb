"""Datasheet-extracted part facts on the part ref (datasheet-facts-mesh).

The fixture datasheet is a small excerpt in the shape Marker's pipeline
produces for a real LDO datasheet (pin-functions table + absolute-max +
an I²C-style address/strap table); the facts are what a ``datasheet_facts``
extraction would write. Network/LLM: none — this file exercises the
write/validate/read surface only.
"""

from __future__ import annotations

from typing import Any

from precis.dispatch import Hub
from precis.store.types import ChunkInsert
from precis.vendor import catalog
from precis.vendor import datasheet_facts as df
from precis.vendor import datasheets as pcb_datasheets

# Excerpt shape a real LDO datasheet produces after Marker chunking:
# a pin-functions table, an absolute-maximum table, and a strap table.
_DS_TEXT = (
    "5 Pin Functions\n"
    "PIN  NO.  NAME  DESCRIPTION\n"
    "1    EN    Enable input. Drive high to enable; do not float.\n"
    "2    GND   Ground.\n"
    "3    IN    Input supply. A 1 uF X5R or better capacitor is required "
    "from IN to GND, placed within 5 mm of the pin.\n"
    "5    OUT   Regulated output. Requires 2.2 uF minimum output "
    "capacitance for stability.\n"
    "4    NC    No internal connection.\n\n"
    "Absolute Maximum Ratings: IN −0.3 V to 6.0 V; EN −0.3 V to 6.0 V; "
    "OUT −0.3 V to VIN + 0.3 V.\n"
    "Recommended: VIN 1.5 V to 5.5 V; EN VIH min 0.9 V, VIL max 0.4 V.\n"
    "ADDR pin strapping: ADDR=GND → 0x48; ADDR=VDD → 0x49; ADDR=SDA → "
    "0x4A; ADDR=SCL → 0x4B."
)


def _catalog(store, lcsc: str = "C5446") -> int:
    row = catalog.normalize_jlcparts_row(
        {
            "lcsc": int(lcsc[1:]),
            "manufacturer": "Acme",
            "mfr_part": "ACME-LDO33",
            "description": "3.3V 300mA LDO SOT-23-5",
            "basic": 1,
            "stock": 500,
            "package": "SOT-23-5",
            "datasheet": "https://example.invalid/ds.pdf",
        }
    )
    assert row is not None
    store.parts_import([row])
    return store.ensure_part_ref(lcsc)


def _datasheet(store) -> tuple[int, list[int]]:
    """A datasheet ref with three body chunks (page_first set as Marker
    records it); returns (ref_id, chunk_ids)."""
    ds = store.insert_ref(
        kind="datasheet", slug="acme-ldo33", title="ACME-LDO33 datasheet"
    )
    rows = store.chunks.insert_chunks(
        ds.id,
        [
            ChunkInsert(ord=0, text=_DS_TEXT[:120], meta={}),
            ChunkInsert(ord=1, text=_DS_TEXT[120:], meta={}),
            ChunkInsert(ord=2, text="Application circuit and layout notes.", meta={}),
        ],
    )
    ids = [r.id for r in rows]
    with store.pool.connection() as conn:
        conn.execute(
            "UPDATE chunks SET page_first = 5, page_last = 5 WHERE chunk_id = ANY(%s)",
            (ids[:2],),
        )
        conn.execute(
            "UPDATE chunks SET page_first = 9, page_last = 9 WHERE chunk_id = %s",
            (ids[2],),
        )
    return ds.id, ids


def _payload(chunk_id: int) -> dict[str, Any]:
    return {
        "packages": {
            "SOT-23-5": {
                "pins": [
                    {
                        "pin": "1",
                        "name": "EN",
                        "function": "enable input",
                        "etype": "input",
                        "rail": "VIN",
                        "vih": 0.9,
                        "vil": 0.4,
                        "confidence": 0.9,
                        "page": 5,
                        "chunk_id": chunk_id,
                    },
                    {
                        "pin": "3",
                        "name": "IN",
                        "function": "input supply",
                        "etype": "power_in",
                        "rail": "VIN",
                        "max_voltage_v": 6.0,
                        "confidence": 0.95,
                        "page": 5,
                        "chunk_id": chunk_id,
                    },
                    {
                        "pin": "5",
                        "name": "OUT",
                        "etype": "power_out",
                        "confidence": 0.6,
                        "page": 5,
                        "chunk_id": chunk_id,
                    },
                ],
                "required_externals": [
                    {
                        "pins": ["3"],
                        "part_class": "capacitor",
                        "value": "1uF",
                        "min_dielectric": "X5R",
                        "max_distance_mm": 5.0,
                        "note": "input capacitor",
                        "confidence": 0.8,
                        "page": 5,
                        "chunk_id": chunk_id,
                    }
                ],
                "conditional_tables": [
                    {
                        "name": "i2c address",
                        "inputs": ["ADDR"],
                        "output_key": "address",
                        "rows": [
                            {"ADDR": "GND", "address": "0x48"},
                            {"ADDR": "VDD", "address": "0x49"},
                        ],
                        "confidence": 0.85,
                        "page": 5,
                        "chunk_id": chunk_id,
                    }
                ],
            }
        }
    }


# ── the datasheet_facts extraction job ───────────────────────────────


from precis.workers.job_types import datasheet_facts as fj


def _linked(store, lcsc: str = "C5446"):
    """Part ref + a chunked datasheet linked ``datasheet-of`` it."""
    part_id = _catalog(store, lcsc)
    ds_id, chunk_ids = _datasheet(store)
    store.add_link(
        src_ref_id=ds_id, dst_ref_id=part_id, relation="datasheet-of", set_by="system"
    )
    return part_id, ds_id, chunk_ids


class _FakeCtx:
    def __init__(self, store, ref_id, params):
        self.store = store
        self.ref_id = ref_id
        self.title = "facts"
        self.meta = {"params": params}
        self.chunks: list = []
        self.status = None
        self.meta_set: dict = {}
        self.failure = None
        self.deferred: list[str] = []
        self.defer = None

    def set_status(self, s):
        self.status = s

    def append_chunk(self, kind, text):
        self.chunks.append((kind, text))

    def set_meta(self, **kw):
        self.meta_set.update(kw)

    def record_failure(self, msg, **kw):
        self.failure = msg

    def is_cancel_requested(self):
        return False

    def park(self, wake, note):
        self.deferred.append(note)
        return True


def _job_handler(store):
    from precis.handlers.job import JobHandler

    return JobHandler(hub=Hub(store=store))


def _board_with(store, lcsc: str = "C5446") -> int:
    """A pcb ref whose live instance carries ``lcsc`` (the enqueue door's
    ``live_lcscs`` needs a real board, not a bare ref). The put itself
    already runs ``_queue_datasheets`` — pull first, then facts."""
    from precis_pcb.handler import PcbHandler

    resp = PcbHandler(hub=Hub(store=store)).put(
        id="b1",
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "ldo",
                    "footprint": "SOT-23-5",
                    "part": lcsc,
                    "x": 10.0,
                    "y": 10.0,
                    "pins": [{"name": "1"}, {"name": "3"}],
                }
            ]
        },
    )
    ref = store.get_ref(kind="pcb", id="b1")
    assert ref is not None, resp.body
    return ref.id


def _facts_job(store):
    with store.pool.connection() as conn:
        return conn.execute(
            "SELECT ref_id, parent_id, meta->'params'->>'lcsc' FROM refs "
            "WHERE kind='job' AND meta->>'job_type'='datasheet_facts'"
        ).fetchone()


def test_put_enqueues_facts_next_to_pull(store):
    """A put with a C-number queues the pull AND the extraction; the facts
    job is parented on the board and idempotent on the lcsc."""
    _catalog(store)
    board_id = _board_with(store)
    row = _facts_job(store)
    assert row is not None
    assert row[1] == board_id and row[2] == "C5446"
    job = _job_handler(store)
    assert pcb_datasheets.enqueue_facts(store, job, board_id) == 0


def test_enqueue_facts_skips_extracted(store):
    _with_facts(store)
    board_id = _board_with(store)
    job = _job_handler(store)
    # Facts already extracted for this part -> no job minted.
    assert pcb_datasheets.enqueue_facts(store, job, board_id) == 0


def test_facts_job_parks_while_pull_in_flight(store):
    """A facts job that wins the race against its pull defers instead of
    recording no_datasheet."""
    part_id = _catalog(store)
    _board_with(store)  # the put queued a datasheet_pull for C5446
    assert pcb_datasheets.pull_in_flight(store, "C5446")

    ctx = _FakeCtx(store, 7, {"lcsc": "C5446"})
    ctx.defer = ctx.park
    fj._dispatch(ctx, fj.SPEC)
    assert ctx.deferred and "in flight" in ctx.deferred[0]
    # nothing recorded on the part — the state is a wait, not a failure
    ref = store.get_ref(kind="part", id=part_id)
    assert "datasheet_facts" not in (ref.meta or {})


# ── the part:<C#>~<pin> link selector ────────────────────────────────


def _with_facts(store):
    part_id, ds_id, chunk_ids = _linked(store)
    df.write_facts(store, part_id, _payload(chunk_ids[0]), datasheet_ref_id=ds_id)
    return part_id, ds_id, chunk_ids
