"""Shared document-host fixtures and the adapters used to replay recordings."""

from __future__ import annotations

import copy
import json
import sys
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from precis.config import PrecisConfig
from precis.dispatch import Hub
from precis.errors import BadInput, Conflict, NotFound
from precis.jobs.checklist_sync import load_checklist_file
from precis.runtime import PrecisRuntime
from precis.store._events_ops import RefEvent
from precis.store._heartbeat_ops import HostHeartbeat
from precis.store._links_ops import _canonical_edge, canonical_relation
from precis.store.types import ChunkInsert, ChunkRow, Link, Ref, ResolvedHandle, Tag
from precis.utils import handle_registry
from precis.workers.executors import _common
from precis.workers.job_types import get_job_type
from precis_pcb.checklists import checklists_dir
from precis_pcb.design_files import design_from_batch, load_design, write_design
from precis_pcb.design_web import PageEdit
from precis_pcb.handler import PcbHandler
from tests.host_memory import MemoryHost


def job_context(host, store, job, case):
    """Record dispatch callbacks and update in-memory job records outside a replay."""
    events = []
    requests = []
    renewals = 0

    def append_chunk(kind, text):
        events.append({"call": "append_chunk", "kind": kind, "text": text})
        if case is None:
            _append_chunk(store, job.id, kind, text)

    def record_failure(message, **kwargs):
        events.append({"call": "record_failure", "message": message, "kwargs": kwargs})
        if case is None:
            with store.atomic():
                _append_chunk(store, job.id, "job_event", message)
                store.update_ref(
                    job.id, meta_patch={"error": _common._error_meta(message), **kwargs}
                )
                store.add_tag(
                    job.id, Tag.closed("STATUS", "failed"), replace_prefix=True
                )

    def set_meta(**fields):
        events.append({"call": "set_meta", "kwargs": deepcopy(fields)})
        if case is None:
            store.update_ref(job.id, meta_patch=fields)

    def set_status(value):
        events.append({"call": "set_status", "value": value})
        if case is None:
            store.add_tag(job.id, Tag.closed("STATUS", value), replace_prefix=True)

    def renew():
        nonlocal renewals
        renewals += 1
        events.append({"call": "renew_lease"})
        return True

    fields = dict(
        store=store,
        ref_id=job.id,
        title=job.title,
        meta=job.meta,
        set_status=set_status,
        append_chunk=append_chunk,
        set_meta=set_meta,
        record_failure=record_failure,
        is_cancel_requested=lambda: False,
        renew_lease=renew,
    )
    if case is not None:
        from tests.test_pcb_argue_job import _fake_route
        from tests.test_pcb_review_job import _Model

        fake = (
            _Model(case.model)
            if case.job_type == "pcb_review"
            else _fake_route(case.model)
        )

    def record_ask(ask):
        def ask_host(**request):
            events.append({"call": "model_request", "index": len(requests)})
            requests.append(deepcopy(request))
            if case is not None:
                assert case.model is not None, f"{case.name}: unexpected model call"
                host.models.answers.append(fake(SimpleNamespace(**request)))
            return ask(**request)

        return ask_host

    return (
        SimpleNamespace(host=host, **fields),
        record_ask,
        lambda: dict(events=events, requests=requests, lease_renewals=renewals),
    )


def memory_job(host, records, case, meta):
    job = SimpleNamespace(**meta["outside_before"]["job"])
    return dispatch_host_job(host, records, job, case.job_type, case=case)


def dispatch_host_job(host, records, job, job_type, *, case=None):
    first_request = len(host.models.requests)
    ask = host.models.ask
    try:
        ctx, record_ask, result = job_context(host, records, job, case)
        host.models.ask = record_ask(ask)
        spec = get_job_type(job_type)
        spec.dispatch(ctx, spec)
    finally:
        host.models.ask = ask
    output = result()
    assert host.models.requests[first_request:] == output["requests"]
    return json.loads(json.dumps(output, allow_nan=False))


def _append_chunk(records, number, kind, text, *, meta=None):
    with records.atomic() as conn:
        rows = records.chunks.list_chunks_for_ref(number, conn=conn)
        block = ChunkInsert(
            ord=max((b.ord for b in rows), default=-1) + 1,
            text=text,
            meta={**(meta or {}), "chunk_kind": kind},
        )
        return records.chunks.insert_chunks(number, [block], conn=conn)[0]


@pytest.fixture
def run_job(host, records):
    """Dispatch a queued job by number, or a job for the given PCB number."""

    def run(job_type, number, **params):
        job = records.get_ref(kind="job", id=number)
        if job is None:
            fields = {"pcb_ref_id": number, **params}
            job = next(
                (
                    j
                    for j in records.recent_refs(["job"], parent_id=number, limit=None)
                    if j.meta["job_type"] == job_type
                    and all(j.meta["params"].get(k) == v for k, v in fields.items())
                    and Tag.closed("STATUS", "queued") in records.tags_for(j.id)
                ),
                None,
            )
            if job is None:
                queued = host.jobs.queue(
                    job_type=job_type,
                    executor=sorted(get_job_type(job_type).compatible_executors)[0],
                    parent_id=number,
                    params=fields,
                    idem_key=f"test:{job_type}:{number}:{len(host.jobs.queued)}",
                )
                job = records.get_ref(kind="job", id=queued.ref_id)
        elif job.meta["job_type"] != job_type or (
            params and any(job.meta["params"].get(k) != v for k, v in params.items())
        ):
            raise ValueError("job type or parameters disagree with the queued record")
        records.add_tag(job.id, Tag.closed("STATUS", "running"), replace_prefix=True)
        try:
            result = dispatch_host_job(host, records, job, job_type)
        except Exception:
            records.add_tag(job.id, Tag.closed("STATUS", "failed"), replace_prefix=True)
            raise
        if Tag.closed("STATUS", "running") in records.tags_for(job.id):
            records.add_tag(
                job.id, Tag.closed("STATUS", "succeeded"), replace_prefix=True
            )
        return result

    return run


@pytest.fixture
def seed_board(handler, host):
    """Put a batch and return its design number for a worker or kind hook."""

    def seed(slug, batch):
        handler.put(id=slug, args=batch)
        number = host.documents().thing(slug)
        assert number is not None
        return number

    return seed


class _PlaceContext(SimpleNamespace):
    @property
    def summaries(self):
        return [
            (event["kind"], event["text"])
            for event in self.observations()["events"]
            if event["call"] == "append_chunk"
        ]

    @property
    def failures(self):
        return [
            (event["message"], event["kwargs"].get("failure_class"))
            for event in self.observations()["events"]
            if event["call"] == "record_failure"
        ]

    @property
    def meta(self):
        return self.store.get_ref(kind="job", id=self.ref_id).meta


@pytest.fixture
def place_context(host, records):
    """Observe dispatch callbacks, including callbacks before a refusal."""

    def create(params):
        job = records.insert_ref(
            kind="job",
            slug=None,
            title="Place",
            parent_id=params["pcb_ref_id"],
            meta={"executor": "job_inproc", "job_type": "pcb_place", "params": params},
        )
        ctx, _, observations = job_context(host, records, job, None)
        fields = dict(vars(ctx))
        del fields["meta"]  # Read back the metadata persisted by the worker.
        return _PlaceContext(observations=observations, **fields)

    return create


@pytest.fixture
def job_reader(host, records):
    from precis_pcb.design_jobs import JobEdit

    return lambda number: JobEdit.for_number(host, records, number)


@pytest.fixture
def board_reader(handler):
    """Open the current document reader for a kernel or a core kind hook."""

    def read(number):
        target, ref = handler._read_target(number)
        assert ref is not None
        return target.store

    return read


@pytest.fixture
def run_queued_place(records, run_job):
    """Run the place job queued by the put and require it to finish successfully."""

    def run(parent):
        (job,) = (
            job
            for job in records.recent_refs(["job"], parent_id=parent, limit=None)
            if job.meta["job_type"] == "pcb_place"
            and Tag.closed("STATUS", "queued") in records.tags_for(job.id)
        )
        run_job("pcb_place", job.id)
        assert Tag.closed("STATUS", "succeeded") in records.tags_for(job.id)

    return run


@pytest.fixture
def reference_place(run_queued_place, records, board_reader):
    """Keep the per-seed diagnostic written by the reference-board tests."""

    def run(parent):
        try:
            run_queued_place(parent)
        finally:
            (job,) = records.recent_refs(["job"], parent_id=parent, limit=None)
            (status,) = [
                t.value for t in records.tags_for(job.id) if t.prefix == "STATUS"
            ]
            seed = job.meta["params"].get("seed", 0)
            path = (
                Path(".scratch/r14-route-gate")
                / f"reference-{job.meta['job_type']}-seed{seed}.json"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            data = dict(
                job_id=job.id,
                status=status,
                meta=job.meta,
                routes=board_reader(parent).pcb_routes_get(parent),
            )
            path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

    return run


def job_recording_records(meta):
    """The installed checklists and the host records visible before dispatch."""
    state = MemoryRecords(MemoryHost(allocate=count(1).__next__))
    for rows in meta["outside_before"].get("verdicts", {}).values():
        state._verdicts.extend(deepcopy(list(rows.values())))

    # The comparison must still fail if a job tries to read design tables.
    class Records:
        def __init__(self):
            self.unexpected = []

        def __getattr__(self, name):
            self.unexpected.append(name)
            raise AssertionError(f"unexpected records call: {name}")

    records = Records()
    for name in (
        "recent_refs",
        "part_ref_id",
        "checklist_get",
        "checklist_assignment_live",
        "checklist_items_current",
        "checklist_verdicts_latest_for_target",
    ):
        setattr(records, name, getattr(state, name))
    records.checklist_verdict_insert = Mock(wraps=state.checklist_verdict_insert)
    return records


def host_client(
    host, records, tmp_path, *, live_runtime=None, handler=None, auth_required=False
):
    from fastapi.testclient import TestClient

    from precis_pcb.web import register
    from precis_web.app import create_app
    from precis_web.config import WebConfig

    if live_runtime is not None:
        # Leave the regular boot verdict and all other handlers intact.
        # The test app supplies the host at the PCB construction boundary.
        from functools import partialmethod

        from precis.dispatch import boot
        from precis.runtime import PrecisRuntime

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                PcbHandler, "__init__", partialmethod(PcbHandler.__init__, host=host)
            )
            hub = boot(store=records, boot_writes=False)
        assert hub.handler_for("pcb").host is host
        runtime = PrecisRuntime(config=live_runtime.config, hub=hub)
    else:
        if handler is None:
            hub = Hub(store=records)
            handler = PcbHandler(hub=hub, host=host)
            hub.register_handler("pcb", handler)
        else:
            hub = handler.hub

        def dispatch(verb, call, **kw):
            fields = dict(call)
            assert fields.pop("kind") == "pcb"
            if "__extras__" in fields:
                fields["args"] = fields.pop("__extras__")
            return getattr(handler, verb)(**fields).body, False

        runtime = SimpleNamespace(store=records, hub=hub, dispatch_with_status=dispatch)
    with pytest.MonkeyPatch.context() as patch:
        if live_runtime is None:
            patch.setattr(
                "precis_web.plugins.load_web_plugins",
                lambda app: register(app, host=host),
            )
        else:
            patch.setattr(
                "precis_pcb.web.register", lambda app: register(app, host=host)
            )
        app = create_app(
            runtime=runtime,
            web_config=WebConfig(auth_required=auth_required, corpus_dir=tmp_path),
        )
    return TestClient(app)


class WebRecordingRecords:
    def __init__(self):
        self.part = SimpleNamespace(id=1, meta={})
        self.forbidden = []

    def ensure_part_ref(self, lcsc):
        return self.part.id

    def update_ref(self, number, *, meta_patch):
        assert number == self.part.id
        self.part.meta.update(meta_patch)

    def get_ref(self, *, kind, id, **kw):
        if kind == "pcb":
            self.forbidden.append("get_ref(pcb)")
            raise AssertionError(self.forbidden)
        if kind == "part" and id == self.part.id:
            return self.part
        return None

    def recent_refs(self, *args, **kw):
        return []

    def recent_heartbeats(self):
        return []

    def __getattr__(self, key):
        if key.startswith("pcb_") or key in {
            "pool",
            "execute",
            "tx",
            "resolve_live_slug_ref",
            "load_snapshot",
        }:
            # The host shell asks for its own navigation counts.
            if sys._getframe(1).f_globals["__name__"] in {
                "precis_web.nav",
                "precis.todo.asks_view",
            }:
                raise AttributeError(key)
            self.forbidden.append(key)
            raise AssertionError(f"design accessed records.{key}")
        raise AttributeError(key)


class ConversationRecordingRecords(WebRecordingRecords):
    """The host's serialized append boundary, backed by an in-memory conversation."""

    def __init__(self, ref, block):
        super().__init__()
        self.number = ref["id"]
        at = datetime.fromisoformat(block["created_at"])
        self.rows = MemoryRecords(
            MemoryHost(allocate=count(self.number).__next__), clock=lambda: at
        )
        self.chunks = self.rows.chunks

    def get_ref(self, *, kind, id, **kw):
        if kind == "conv":
            return self.rows.get_ref(kind=kind, id=id, **kw)
        return super().get_ref(kind=kind, id=id, **kw)

    def links_for(self, number, *, relation, direction):
        assert (number, relation, direction) == (self.number, "related-to", "out")
        return self.rows.links_for(number, relation=relation, direction=direction)

    def atomic(self):
        return self.rows.atomic()


def op_recording_records(case, meta):
    """The same host-side inputs that _prepare supplied the recorder."""
    methods = [
        "tx",
        "recent_refs",
        "links_for",
        "fetch_refs_by_ids",
        "add_link",
        "add_tag",
        "remove_tag",
        "live_slug_owner",
        "get_ref",
        "part_ref_id",
        "tags_for",
        "checklist_get",
        "checklist_items_current",
        "checklist_assignment_live",
        "checklist_verdicts_latest_for_target",
        "resolve_handle",
        "valid_relations",
        "relation_constraints",
        "ancestors",
        "add_link_or_propose",
        "remove_link",
    ]
    state = MemoryRecords(MemoryHost(allocate=count(1).__next__))
    for number, row in enumerate(meta["catalog"]["availability"], 1000):
        if row["basic"] is not None:
            lcsc = row["part_lcsc"]
            part_meta = {}
            if case.name == "041-datasheets-force":
                part_meta["datasheet_pull"] = {
                    "status": "failed",
                    "reason": "no_url",
                    "at": "2000-01-01T00:00:00Z",
                }
            state._refs[number] = state._ref(number, "part", lcsc, lcsc, part_meta)
            state._host.catalog.records[lcsc] = number
    if case.op == "link":
        number = int(meta["calls"][0][1]["target"].split(":")[1])
        state._refs[number] = state._ref(number, "quest", None, "Quest", {})
    records = Mock(spec=methods, wraps=state)
    return records


class MemoryRecords:
    """Store methods needed by the document path. Designs and jobs publish their
    Ref rows here using the same number allocator as other kinds. The connection
    token for an atomic edit is the serialized memory transaction itself.
    """

    def __init__(self, host, *, clock=None):
        self._clock = clock or (lambda: datetime.now(UTC))
        self._host = host
        self._allocate = host.documents().allocate
        self._lock = host.documents()._lock
        self._refs = {}
        self._hints = []
        self._heartbeats = {}
        self._edges = {}
        self._tags = defaultdict(dict)
        self._events = []
        self._chunks = defaultdict(list)
        self._checklists = {}
        self._assignments = set()
        self._items = []
        self._verdicts = []
        self._notes = []
        host.documents().on_change = self._design_changed
        host.jobs.on_queue = self._queued
        for path in sorted(checklists_dir().glob("*.yaml")):
            file = load_checklist_file(path)
            row = self.checklist_create(
                name=file.name, default_for=file.default_for, origin="shipped"
            )
            for item in file.items:
                self.checklist_item_add_rev(
                    checklist_id=row["id"],
                    rev=1,
                    origin="shipped",
                    name=item["name"],
                    phase=item.get("phase"),
                    severity=item.get("severity") or "advisory",
                    decidability=item.get("decidability") or "judgment",
                    prevents=item.get("prevents"),
                    applies=item.get("applies"),
                    body=item.get("body"),
                )

    @property
    def chunks(self):
        return self

    @contextmanager
    def atomic(self):
        with self._lock:
            tables = (
                "_refs",
                "_heartbeats",
                "_edges",
                "_tags",
                "_events",
                "_chunks",
                "_checklists",
                "_assignments",
                "_items",
                "_verdicts",
                "_notes",
            )
            docs = self._host.documents()
            state = [
                (self, tables),
                (
                    docs,
                    (
                        "_docs",
                        "_content",
                        "_versions",
                        "_things",
                        "_numbers",
                        "assigned_numbers",
                    ),
                ),
                (self._host.jobs, ("queued", "_answers", "assigned_numbers")),
                (self._host.catalog, ("records",)),
            ]
            saved = [
                (obj, {key: deepcopy(getattr(obj, key)) for key in keys})
                for obj, keys in state
            ]
            try:
                yield self
            except BaseException:
                for obj, values in saved:
                    vars(obj).update(values)
                raise

    tx = atomic

    def _ref(self, number, kind, slug, title, meta, **fields):
        now = self._clock()
        return Ref(
            id=number,
            kind=kind,
            slug=slug,
            title=title,
            meta=deepcopy(meta or {}),
            provider=fields.pop("provider", None),
            created_at=now,
            updated_at=now,
            retired_at=None,
            **fields,
        )

    def insert_ref(self, *, kind, slug, title, meta=None, conn=None, **fields):
        if slug is not None and self.live_slug_owner(slug):
            raise Conflict(f"slug {slug} is taken")
        ref = self._ref(self._allocate(), kind, slug, title, meta, **fields)
        self._refs[ref.id] = ref
        return deepcopy(ref)

    def _queued(self, number, row):
        meta = {k: deepcopy(v) for k, v in row.items() if k != "parent_id"}
        self._refs[number] = self._ref(
            number, "job", None, row["job_type"], meta, parent_id=row["parent_id"]
        )
        self.add_tag(number, Tag.closed("STATUS", "queued"))

    def _design_changed(self, number, slug, description):
        now = self._clock()
        ref = self._refs.get(number)
        if description is None:
            if ref:
                self._refs[number] = replace(
                    ref, slug=slug, retired_at=now, updated_at=now
                )
        elif ref is None:
            self._refs[number] = self._ref(
                number, "pcb", slug, description.title, dict(description.data)
            )
        else:
            self._refs[number] = replace(
                ref,
                slug=slug,
                title=description.title,
                meta={**ref.meta, **description.data},
                updated_at=now,
                retired_at=None,
            )

    def get_ref(self, *, kind, id, include_deleted=False, conn=None):
        ref = (
            self._refs.get(id)
            if isinstance(id, int)
            else next((r for r in self._refs.values() if r.slug == id), None)
        )
        return (
            deepcopy(ref)
            if ref and ref.kind == kind and (include_deleted or ref.retired_at is None)
            else None
        )

    def fetch_refs_by_ids(self, ref_ids, *, include_deleted=True, conn=None):
        return {
            n: deepcopy(ref)
            for n in ref_ids
            if (ref := self._refs.get(n))
            and (include_deleted or ref.retired_at is None)
        }

    def live_slug_owner(self, slug, *, conn=None):
        return next(
            (
                deepcopy(r)
                for r in self._refs.values()
                if r.slug == slug and r.retired_at is None
            ),
            None,
        )

    def update_ref(self, ref_id, *, title=None, meta_patch=None, conn=None):
        ref = self._refs.get(ref_id)
        if ref is None or ref.retired_at is not None:
            raise NotFound(f"ref id={ref_id} not found")
        self._refs[ref_id] = replace(
            ref,
            title=ref.title if title is None else title,
            meta={**ref.meta, **deepcopy(meta_patch or {})},
            updated_at=datetime.now(UTC),
        )
        return deepcopy(self._refs[ref_id])

    def recent_refs(
        self,
        kinds,
        *,
        parent_id=None,
        limit=30,
        offset=0,
        updated_since=None,
        deleted=False,
    ):
        refs = [
            r
            for r in self._refs.values()
            if r.kind in kinds
            and (r.retired_at is not None) == deleted
            and (updated_since is None or r.updated_at >= updated_since)
            and (parent_id is None or r.parent_id == parent_id)
        ]
        return deepcopy(
            sorted(refs, key=lambda r: r.updated_at, reverse=True)[
                offset : None if limit is None else offset + limit
            ]
        )

    def emit_hint(self, hint):
        self._hints.append(hint)

    def list_refs(
        self,
        *,
        kind=None,
        order_by="updated_desc",
        id_max=None,
        id_min=None,
        limit=50,
        offset=0,
    ):
        kinds = {kind} if isinstance(kind, str) else kind
        rows = [
            ref
            for ref in self._refs.values()
            if ref.retired_at is None
            and (kinds is None or ref.kind in kinds)
            and (id_max is None or ref.id <= id_max)
            and (id_min is None or ref.id >= id_min)
        ]
        field, direction = order_by.rsplit("_", 1)
        attr = {"id": "id", "updated": "updated_at", "created": "created_at"}[field]
        rows.sort(key=lambda r: (getattr(r, attr), r.id), reverse=direction == "desc")
        return deepcopy(rows[offset : None if limit is None else offset + limit])

    def record_heartbeat(
        self,
        host,
        *,
        temp_c=None,
        load1=None,
        load5=None,
        load15=None,
        meta=None,
        conn=None,
    ):
        fields = deepcopy(meta or {})
        previous = self._heartbeats.get(host)
        if previous is not None:
            for key in (
                "boot_ids",
                "activity",
                "nas_ok_by_process",
                "code_sha_by_process",
            ):
                fields[key] = {**previous.meta.get(key, {}), **fields.get(key, {})}
        self._heartbeats[host] = HostHeartbeat(
            host, self._clock(), temp_c, load1, load5, load15, fields
        )

    def recent_heartbeats(self):
        return [deepcopy(self._heartbeats[key]) for key in sorted(self._heartbeats)]

    def retire_ref(self, ref_id, *, conn=None):
        ref = self._refs.get(ref_id)
        if ref is None or ref.retired_at is not None:
            raise NotFound(f"ref id={ref_id} not found (or already deleted)")
        now = self._clock()
        self._refs[ref_id] = replace(ref, retired_at=now, updated_at=now)

    def count_web_users(self, *, enabled_only=True):
        return 0

    def part_row(self, lcsc):
        return self._host.catalog.part(lcsc)

    def ensure_part_ref(
        self, lcsc, *, set_by="agent", uncatalogued_ok=False, conn=None
    ):
        lcsc = lcsc.strip().upper()
        if (number := self.part_ref_id(lcsc)) is not None:
            return number
        part = self._host.catalog.part(lcsc)
        if part is None and not uncatalogued_ok:
            raise NotFound(f"part {lcsc} not in catalog")
        title = " — ".join(
            v
            for v in ((part or {}).get("mfr_part"), (part or {}).get("description"))
            if v
        )
        ref = self.insert_ref(
            kind="part",
            slug=lcsc,
            title=title or lcsc,
            meta={"set_by": set_by} | ({"uncatalogued": True} if part is None else {}),
        )
        self._host.catalog.records[lcsc] = ref.id
        return ref.id

    def part_footprint_get(self, lcsc):
        return self._host.catalog.footprint(lcsc)

    def component_role_categories(self):
        # The resistor declaration installed by the host's migration 0205.
        return {
            "resistor": {
                "category_id": "resistor",
                "name": "Resistor",
                "spec_roles": {
                    "jlcparts": {
                        "match": "Resistor",
                        "identity": ["package"],
                        "params": {
                            "Resistance": {"free": True},
                            "Power(Watts)": {"envelope": {"rule": "at_least"}},
                            "Tolerance": {"envelope": {"rule": "at_most"}},
                        },
                        "tool": {"package": {"kind": "reflow"}},
                    }
                },
            }
        }

    def parts_import(self, rows):
        restocked = 0
        for row in rows:
            number = row["lcsc"]
            previous = self._host.catalog.part(number)
            stock = int(row.get("stock") or 0)
            up = previous is not None and stock > int(previous.get("stock") or 0)
            restocked += up
            part = previous or {}
            part.update({k: deepcopy(v) for k, v in row.items() if v is not None})
            part.update(
                basic=bool(row.get("basic")),
                stock=stock,
                restock_count=part.get("restock_count", 0) + up,
                ewma_stock=0.7 * part.get("ewma_stock", stock) + 0.3 * stock,
                refreshed_at=self._clock().isoformat(),
            )
            self._host.catalog.parts[number] = part
        return {"upserted": len(rows), "restocked": restocked}

    def part_ref_id(self, lcsc, *, conn=None):
        return self._host.catalog.record(lcsc.strip().upper())

    def add_tag(
        self,
        ref_id,
        tag,
        *,
        pos=None,
        set_by="agent",
        replace_prefix=False,
        expires_at=None,
        system_owned_only=False,
        conn=None,
    ):
        tags = self._tags[ref_id, pos]
        if system_owned_only and tag in tags and tags[tag][0] != "system":
            return
        if replace_prefix and tag.prefix:
            for prior in list(tags):
                if prior.prefix == tag.prefix and prior != tag:
                    del tags[prior]
        tags[tag] = (set_by, expires_at)

    def remove_tag(self, ref_id, tag, *, pos=None, system_owned_only=False, conn=None):
        tags = self._tags[ref_id, pos]
        if tag not in tags or (system_owned_only and tags[tag][0] != "system"):
            return False
        del tags[tag]
        return True

    def tags_for(self, ref_id, *, pos=None, conn=None):
        now = datetime.now(UTC)
        return [
            t
            for t, (_, expires) in self._tags[ref_id, pos].items()
            if expires is None or expires > now
        ]

    def add_link(
        self,
        *,
        src_ref_id,
        dst_ref_id,
        relation="related-to",
        src_pos=None,
        dst_pos=None,
        set_by="agent",
        meta=None,
        merge_meta=False,
        conn=None,
    ):
        relation, src_ref_id, dst_ref_id, src_pos, dst_pos = _canonical_edge(
            relation, src_ref_id, dst_ref_id, src_pos, dst_pos
        )
        if src_ref_id == dst_ref_id and src_pos == dst_pos:
            raise BadInput("cannot link an endpoint to itself")
        key = (src_ref_id, src_pos, dst_ref_id, dst_pos, relation)
        edge = self._edges.get(key)
        if edge is None:
            edge = Link(
                self._allocate(),
                src_ref_id,
                src_pos,
                dst_ref_id,
                dst_pos,
                relation,
                set_by,
                deepcopy(meta or {}),
                datetime.now(UTC),
            )
        elif merge_meta:
            edge = replace(edge, meta={**edge.meta, **deepcopy(meta or {})})
        self._edges[key] = edge
        return deepcopy(edge)

    add_link_or_propose = add_link

    def remove_link(
        self,
        *,
        src_ref_id,
        dst_ref_id,
        relation=None,
        src_pos=None,
        dst_pos=None,
        conn=None,
    ):
        relation, src_ref_id, dst_ref_id, src_pos, dst_pos = _canonical_edge(
            relation, src_ref_id, dst_ref_id, src_pos, dst_pos
        )
        endpoints = (src_ref_id, src_pos, dst_ref_id, dst_pos)
        matches = [
            key
            for key in self._edges
            if key[:4] == endpoints and (relation is None or relation == key[4])
        ]
        for key in matches:
            del self._edges[key]
        return len(matches)

    def links_for(self, ref_id, *, relation=None, direction="both"):
        inverse = {
            "supersedes": "superseded-by",
            "superseded-by": "supersedes",
            "contains": "part-of",
            "part-of": "contains",
            "cites": "cited-by",
            "cited-by": "cites",
        }
        found = []
        for edge in self._edges.values():
            src, dst = edge.src_ref_id, edge.dst_ref_id
            if relation and edge.relation != relation:
                if edge.relation != (
                    canonical_relation(relation) or inverse.get(relation)
                ):
                    continue
                src, dst = dst, src
            if (src == ref_id and direction in ("out", "both")) or (
                dst == ref_id and direction in ("in", "both")
            ):
                found.append(edge)
        return deepcopy(found)

    def append_event(
        self,
        ref_id,
        *,
        source,
        event,
        payload=None,
        duration_ms=None,
        cost_usd=None,
        conn=None,
    ):
        number = len(self._events) + 1
        self._events.append(
            RefEvent(
                number,
                ref_id,
                datetime.now(UTC),
                source,
                event,
                deepcopy(payload or {}),
                duration_ms,
                cost_usd,
            )
        )
        return number

    def events_for(
        self, ref_id, *, source=None, event=None, limit=100, offset=0, event_id=None
    ):
        if limit <= 0 or offset < 0:
            raise ValueError("limit must be positive and offset nonnegative")
        rows = [
            e
            for e in reversed(self._events)
            if e.ref_id == ref_id
            and (source is None or source == e.source)
            and (event is None or event == e.event)
            and (event_id is None or event_id == e.event_id)
        ]
        return deepcopy(rows[offset : offset + limit])

    def resolve_handle(self, handle, *, conn=None, include_retired=False):
        parsed = handle_registry.parse(handle)
        if parsed is None:
            return None
        kind, is_chunk, number = parsed
        block = None
        if is_chunk:
            block = next(
                (b for rows in self._chunks.values() for b in rows if b.id == number),
                None,
            )
            if block is None:
                return None
            number = block.ref_id
        ref = self.get_ref(kind=kind, id=number, include_deleted=include_retired)
        if ref is None:
            return None
        return ResolvedHandle(
            ref.id,
            kind,
            ref.slug or str(ref.id),
            block.id if block else None,
            block.ord if block else None,
        )

    def valid_relations(self, *, refresh=False):
        from typing import get_args

        from precis.store.types import Relation

        return frozenset(get_args(Relation)) | {
            "serves",
            "contains",
            "datasheet-of",
            "derived-from",
        }

    def relation_constraints(self):
        from precis.store.types import RelationConstraint

        return {
            name: RelationConstraint(
                slug=name,
                inverse_slug=None,
                description="",
                transitive=True,
                domain_kinds=None,
                range_kinds=None,
                functional=False,
                acyclic=True,
            )
            for name in ("serves", "contains", "specialises", "has-prerequisite")
        }

    def ancestors(self, relation, ref_id, max_depth=64, *, conn=None):
        seen = set()
        frontier = {ref_id}
        for _ in range(max_depth):
            frontier = {
                (edge.src_ref_id if edge.dst_ref_id == n else edge.dst_ref_id)
                for n in frontier
                for edge in self.links_for(n, direction="in", relation=relation)
            } - seen
            if not frontier:
                break
            seen.update(frontier)
        return seen

    def insert_chunks(self, ref_id, blocks, *, replace=False, conn=None):
        chunks = [] if replace else list(self._chunks[ref_id])
        inserted = []
        for block in blocks:
            if any(row.ord == block.ord for row in chunks):
                raise Conflict("duplicate chunk ordinal")
            now = self._clock()
            meta = deepcopy(block.meta or {})
            if block.slug is not None:
                meta["slug"] = block.slug
            kind = meta.pop("chunk_kind", "paragraph")
            meta.pop("section_path", None)
            row = ChunkRow(
                self._allocate(),
                ref_id,
                block.ord,
                block.slug,
                block.text,
                block.token_count,
                block.embedding,
                block.density,
                meta,
                now,
                now,
                chunk_kind=kind,
            )
            chunks.append(row)
            inserted.append(row)
        self._chunks[ref_id] = sorted(chunks, key=lambda r: r.ord)
        return deepcopy(inserted)

    def list_chunks_for_ref(
        self, ref_id, *, pos_range=None, with_embedding=False, conn=None
    ):
        return deepcopy(
            [
                row if with_embedding else replace(row, embedding=None)
                for row in self._chunks[ref_id]
                if row.ord >= 0
                and (pos_range is None or pos_range[0] <= row.ord <= pos_range[1])
            ]
        )

    def list_chunks_for_ref_by_kind(self, ref_id, chunk_kind, *, conn=None):
        return deepcopy(
            [row for row in self._chunks[ref_id] if row.chunk_kind == chunk_kind]
        )

    def pcb_job_run_files(self, job_id):
        job = self.get_ref(kind="job", id=job_id)
        run = job.meta.get("topo_run") if job else None
        if not isinstance(run, dict):
            return None
        files = run.get("files")
        files = dict(files) if isinstance(files, dict) else {}
        summary = files.get("summary.txt")
        route = run.get("route")
        return {
            "files": files,
            "summary": str(summary) if summary is not None else "",
            "route": dict(route) if isinstance(route, dict) else {},
        }

    def checklist_sources_text(self, checklist_id, conn):
        from precis.store import Store

        return Store.checklist_sources_text(self, checklist_id, conn)

    def checklist_note_bodies(self, checklist_id, *, conn=None):
        return [
            r["body"]
            for r in self._notes
            if r["checklist_id"] == checklist_id and r["retired_at"] is None
        ]

    def checklist_verdict_evidence_texts(self, checklist_id, *, conn=None):
        current = {
            (r["target_ref_id"], r["item_name"]): r["evidence"]
            for r in self._verdicts
            if r["checklist_id"] == checklist_id and r["retired_at"] is None
        }
        return [
            text
            for evidence in current.values()
            for text in (evidence or {}).values()
            if isinstance(text, str) and text.strip()
        ]

    def checklist_graph_ref_id(self, checklist_id, *, conn=None):
        return next(
            (
                r.id
                for r in self._refs.values()
                if r.kind == "checklist" and r.meta.get("checklist_id") == checklist_id
            ),
            None,
        )

    def checklist_create(self, *, name, origin="local", default_for=None, conn=None):
        row = dict(
            id=len(self._checklists) + 1,
            name=name,
            origin=origin,
            default_for=list(default_for or []),
            created_at=datetime.now(UTC),
            retired_at=None,
        )
        self._checklists[name] = row
        return deepcopy(row)

    def checklist_resolve_ref_any_kind(self, ref_id):
        ref = self._refs.get(ref_id)
        return (ref.id, ref.kind, ref.title) if ref and ref.retired_at is None else None

    def checklist_list(self, *, q=None, limit=50):
        return [
            deepcopy(self._checklists[name])
            for name in sorted(self._checklists)
            if not q or q.casefold() in name.casefold()
        ][:limit]

    def checklist_set_default_for(self, *, checklist_id, default_for, conn=None):
        for row in self._checklists.values():
            if row["id"] == checklist_id:
                row["default_for"] = list(default_for)
                break

    def checklist_get(self, name):
        return deepcopy(self._checklists.get(name))

    def checklist_assign(self, *, target_ref_id, checklist_id):
        key = target_ref_id, checklist_id
        if key in self._assignments:
            return False
        self._assignments.add(key)
        return True

    def checklist_unassign(self, *, target_ref_id, checklist_id):
        key = target_ref_id, checklist_id
        if key not in self._assignments:
            return False
        self._assignments.remove(key)
        return True

    def checklist_assignment_live(self, *, target_ref_id, checklist_id):
        return (target_ref_id, checklist_id) in self._assignments

    def checklist_assignments_for_target(self, target_ref_id, *, target_kind=None):
        from precis_pcb.hooks import PcbKindHooks

        assigned = []
        for c in self._checklists.values():
            default = target_kind in c["default_for"]
            if default and target_kind == "pcb":
                default = PcbKindHooks.checklist_default_applies(
                    self, c, target_ref_id, host=self._host
                )
            if default or (target_ref_id, c["id"]) in self._assignments:
                assigned.append(c)
        return deepcopy(sorted(assigned, key=lambda c: c["name"]))

    def checklist_item_add_rev(
        self,
        *,
        checklist_id,
        name,
        rev,
        phase,
        severity,
        decidability,
        prevents,
        applies,
        body,
        origin,
        target_ref_id=None,
        conn=None,
    ):
        row = dict(
            id=len(self._items) + 1,
            checklist_id=checklist_id,
            name=name,
            rev=rev,
            target_ref_id=target_ref_id,
            created_at=datetime.now(UTC),
            retired_at=None,
            phase=phase,
            severity=severity,
            decidability=decidability,
            prevents=prevents,
            applies=applies,
            body=body,
            origin=origin,
        )
        self._items.append(row)
        return deepcopy(row)

    def checklist_items_current(
        self, checklist_id, *, target_ref_id=None, all_targets=False, conn=None
    ):
        current = {}
        for row in self._items:
            if (
                row["checklist_id"] == checklist_id
                and (all_targets or row["target_ref_id"] in (None, target_ref_id))
                and row["retired_at"] is None
            ):
                if row["rev"] >= current.get(row["name"], {}).get("rev", 0):
                    current[row["name"]] = row
        phases = list(dict.fromkeys(r.get("phase") for r in current.values()))
        return deepcopy(
            sorted(current.values(), key=lambda r: phases.index(r.get("phase")))
        )

    def checklist_verdict_insert(
        self,
        *,
        target_ref_id,
        checklist_id,
        item_name,
        item_rev,
        verdict,
        evidence=None,
        fingerprint=None,
        checked_by=None,
        anchors=None,
        origin="human",
        inputs=None,
    ):
        if origin not in ("human", "machine"):
            raise ValueError(f"unknown verdict origin {origin!r}")
        number = len(self._verdicts) + 1
        self._verdicts.append(
            dict(
                id=number,
                target_ref_id=target_ref_id,
                checklist_id=checklist_id,
                item_name=item_name,
                item_rev=item_rev,
                verdict=verdict,
                evidence=deepcopy(evidence or {}),
                fingerprint=fingerprint,
                checked_by=checked_by,
                anchors=list(anchors or []),
                origin=origin,
                inputs=deepcopy(inputs or {}),
                checked_at=datetime.now(UTC),
                retired_at=None,
            )
        )
        return number

    def checklist_verdicts_latest_for_target(self, *, target_ref_id, checklist_id):
        return {
            r["item_name"]: deepcopy(r)
            for r in self._verdicts
            if (r["target_ref_id"], r["checklist_id"]) == (target_ref_id, checklist_id)
            and r["retired_at"] is None
        }

    def checklist_verdict_latest(self, *, target_ref_id, checklist_id, item_name):
        return self.checklist_verdicts_latest_for_target(
            target_ref_id=target_ref_id, checklist_id=checklist_id
        ).get(item_name)

    def checklist_get_by_id(self, checklist_id):
        return next(
            (deepcopy(c) for c in self._checklists.values() if c["id"] == checklist_id),
            None,
        )

    def checklist_item_current(self, checklist_id, name):
        return next(
            (
                r
                for r in self.checklist_items_current(checklist_id, all_targets=True)
                if r["name"] == name
            ),
            None,
        )

    def checklist_item_max_rev(self, checklist_id, name, *, conn=None):
        return max(
            (
                r["rev"]
                for r in self._items
                if r["checklist_id"] == checklist_id and r["name"] == name
            ),
            default=0,
        )

    def checklist_item_retire(self, *, checklist_id, name, conn=None):
        rows = [
            r
            for r in self._items
            if r["checklist_id"] == checklist_id
            and r["name"] == name
            and r["retired_at"] is None
        ]
        for r in rows:
            r["retired_at"] = datetime.now(UTC)
        return bool(rows)

    def checklist_verdicts_forget(
        self, *, target_ref_id, checklist_id, item_name=None, input_name=None
    ):
        names = set()
        for row in self._verdicts:
            if (
                row["target_ref_id"] == target_ref_id
                and row["checklist_id"] == checklist_id
                and row["origin"] == "machine"
                and row["retired_at"] is None
                and (item_name is None or row["item_name"] == item_name)
                and (input_name is None or input_name in row["inputs"])
            ):
                names.add(row["item_name"])
                row["retired_at"] = datetime.now(UTC)
        return sorted(names)

    def checklist_note_insert(
        self,
        *,
        target_ref_id,
        checklist_id,
        name,
        kind,
        body,
        item_name=None,
        re=None,
        about=None,
        origin="user",
    ):
        number = len(self._notes) + 1
        self._notes.append(
            dict(
                id=number,
                target_ref_id=target_ref_id,
                checklist_id=checklist_id,
                name=name,
                kind=kind,
                body=body,
                item_name=item_name,
                re=re,
                about=list(about or []),
                origin=origin,
                created_at=datetime.now(UTC),
                retired_at=None,
            )
        )
        return number

    def checklist_notes_list(
        self, *, target_ref_id, checklist_id, item_name=None, include_retired=False
    ):
        return deepcopy(
            [
                r
                for r in self._notes
                if r["target_ref_id"] == target_ref_id
                and r["checklist_id"] == checklist_id
                and (item_name is None or r["item_name"] == item_name)
                and (include_retired or r["retired_at"] is None)
            ]
        )

    def checklist_note_remove(self, *, target_ref_id, checklist_id, name):
        removed = False
        for row in self._notes:
            if (row["target_ref_id"], row["checklist_id"], row["name"]) == (
                target_ref_id,
                checklist_id,
                name,
            ) and row["retired_at"] is None:
                row["retired_at"] = datetime.now(UTC)
                removed = True
        return removed


def append_conversation_turn(
    records,
    *,
    slug,
    body,
    author,
    title=None,
    msg_id=None,
    meta=None,
    ref_meta=None,
    related_ref_id=None,
    conn=None,
    before_append=None,
):
    """The conversation handler's append boundary for a records double."""
    from precis.handlers.conversation import AppendedTurn

    with records.atomic() if conn is None else nullcontext(conn) as c:
        ref = records.get_ref(kind="conv", id=slug, include_deleted=True, conn=c)
        created = ref is None
        if ref is not None and ref.retired_at is not None:
            raise BadInput("cannot append to a retired conversation")
        if created:
            ref = records.insert_ref(
                kind="conv",
                slug=slug,
                title=title or f"conversation {slug}",
                meta={
                    **(ref_meta or {}),
                    **({"first_msg_id": msg_id} if msg_id else {}),
                },
                conn=c,
            )
        if before_append:
            before_append(c)
        fields = dict(meta or {}, author=author)
        if msg_id is not None:
            existing = next(
                (
                    b
                    for b in records.list_chunks_for_ref(ref.id)
                    if b.meta.get("msg_id") == msg_id
                ),
                None,
            )
            if existing is not None:
                return AppendedTurn(ref, existing, created, True)
            fields["msg_id"] = msg_id
        block = _append_chunk(
            records, ref.id, fields.get("chunk_kind", "conv_message"), body, meta=fields
        )
        if related_ref_id is not None:
            records.add_link(
                src_ref_id=ref.id,
                dst_ref_id=related_ref_id,
                relation="related-to",
                conn=c,
            )
        return AppendedTurn(ref, block, created)


@pytest.fixture
def host():
    host = MemoryHost(allocate=count(1).__next__)
    queue = host.jobs.queue

    def queue_job(**request):
        reply = queue(**request)
        if reply.reused:
            return replace(
                reply,
                body=(
                    f"existing job id={reply.ref_id} for idem_key={request['idem_key']!r} "
                    "is still active (returning that id instead of creating a duplicate)"
                ),
            )
        return reply

    host.jobs.queue = queue_job
    return host


@pytest.fixture
def records(host, monkeypatch):
    from precis.handlers.conversation import ConversationHandler

    rows = MemoryRecords(host)
    original = ConversationHandler.append_turn

    def append(handler, **fields):
        if handler.store is rows:
            return append_conversation_turn(rows, **fields)
        return original(handler, **fields)

    monkeypatch.setattr(ConversationHandler, "append_turn", append)
    return rows


@pytest.fixture
def handler(host, records):
    hub = Hub(store=records)
    pcb = PcbHandler(hub=hub, host=host)
    hub.register_handler("pcb", pcb)
    return pcb


def capture_page(page):
    from precis_pcb.web import pcb_design

    ref = page.get_ref(kind="pcb", id=page.design.slug)
    return pcb_design.capture_view(page, ref, conn=None)


@pytest.fixture
def page_edit(host, records):
    """Open the same private document snapshot that a web request uses."""
    return lambda slug: PageEdit.open(host, records, slug)


@pytest.fixture
def design(host):
    return lambda slug: load_design(host.documents(), slug)


@pytest.fixture
def document(host):
    def read(slug, name):
        doc = host.documents().read(f"{slug}/{name}")
        return doc.data if doc.data is not None else doc.json

    return read


@pytest.fixture
def read_board_batch(host, records):
    from precis_pcb.board_script import board_batch

    return lambda slug: board_batch(records, slug, host=host)


@pytest.fixture
def plane_rows(handler):
    """Read authored and derived assignments through the design's document reader."""

    def read(slug):
        target, ref = handler._read_target(slug)
        return target.store.pcb_planes_list(ref.id)

    return read


@pytest.fixture
def component(design):
    def read(slug, refdes):
        return next(
            c for c in design(slug).batch()["components"] if c["refdes"] == refdes
        )

    return read


@pytest.fixture
def host_snapshot(host, records):
    """Capture document revisions and the surrounding records for rollback/read checks."""

    def capture():
        docs = host.documents()
        refs = records.recent_refs(["pcb", "job", "part"], limit=None)
        return (
            {name: docs.read(name).revision for name in docs.names()},
            [
                (
                    ref,
                    records.tags_for(ref.id),
                    records.list_chunks_for_ref(ref.id),
                    records.links_for(ref.id),
                )
                for ref in refs
            ],
            deepcopy(host.catalog.footprints),
            deepcopy(host.jobs.queued),
        )

    return capture


@pytest.fixture
def make_design(host, handler, design):
    def make(slug, batch=None, *, via_put=True):
        if batch is None:
            batch = {"components": [], "nets": [], "connections": []}
        if via_put:
            handler.put(id=slug, args=batch)
        else:
            write_design(
                host.documents(), design_from_batch(slug, slug, batch), expect=None
            )
        return design(slug)

    return make


def _upgrade_legacy(fixture: dict[str, Any]) -> dict[str, Any]:
    """Accept a v1 fixture captured before 0221 (``pcb_pin_swaps``).

    Its swap rows become ONE ``pcb_netlist_snapshots`` row holding the full
    effective pin set, the same semantics as the migration's SQL. Footprint
    ``graphics`` (0260) fills its column default on rows captured before the
    column existed, matching what the migration wrote.
    """
    tables = fixture.get("tables", {})
    needs_graphics = any(
        "graphics" not in r
        for t in ("pcb_local_footprints", "part_footprints")
        for r in tables.get(t, ())
    )
    if (
        "pcb_pin_swaps" not in tables or "pcb_netlist_snapshots" in tables
    ) and not needs_graphics:
        return fixture
    fixture = copy.deepcopy(fixture)
    tables = fixture["tables"]
    for t in ("pcb_local_footprints", "part_footprints"):
        for r in tables.get(t, ()):
            r.setdefault("graphics", [])
    if "pcb_pin_swaps" not in tables or "pcb_netlist_snapshots" in tables:
        return fixture
    all_swaps = tables.pop("pcb_pin_swaps")
    swaps = [r for r in all_swaps if not r.get("retired_at")]
    retired_swaps = [r for r in all_swaps if r.get("retired_at")]
    nets = {
        r["net_id"]: r["name"] for r in tables["pcb_nets"] if not r.get("retired_at")
    }
    refdes = {
        r["instance_id"]: r["refdes"]
        for r in tables["pcb_instances"]
        if not r.get("retired_at")
    }
    pin_names = {
        r["pin_id"]: r["name"] for r in tables["pcb_pins"] if not r.get("retired_at")
    }
    declared = {
        (c["instance_id"], c["pin_id"]): nets[c["net_id"]]
        for c in tables["pcb_netconns"]
        if c["net_id"] in nets
    }
    swapped = {(r["instance_id"], r["pin_id"]): nets.get(r["net_id"]) for r in swaps}
    pins = []
    for key in declared.keys() | swapped.keys():
        if key[0] not in refdes or key[1] not in pin_names:
            continue
        decl = declared.get(key)
        net = swapped.get(key) or decl
        entry = {
            "refdes": refdes[key[0]],
            "pin": pin_names[key[1]],
            "net": net,
            "declared": decl,
        }
        if decl is None and net is not None:
            entry["solver_created"] = True
        pins.append(entry)
    pins.sort(key=lambda e: (e["refdes"], e["pin"]))
    every_net = {r["net_id"]: r["name"] for r in tables["pcb_nets"]}
    every_refdes = {r["instance_id"]: r["refdes"] for r in tables["pcb_instances"]}
    every_pin = {r["pin_id"]: r["name"] for r in tables["pcb_pins"]}

    def _verbatim(r: dict[str, Any], *, retired: bool) -> dict[str, Any]:
        out = {
            "swap_id": r["swap_id"],
            "instance_id": r["instance_id"],
            "refdes": every_refdes.get(r["instance_id"]),
            "pin_id": r["pin_id"],
            "pin": every_pin.get(r["pin_id"]),
            "net_id": r["net_id"],
            "net": every_net.get(r["net_id"]),
            "meta": r.get("meta", {}),
            "created_at": r.get("created_at"),
        }
        if retired:
            out["retired_at"] = r["retired_at"]
        return out

    # live rows naming a retired instance/pin/net: carried, never applied
    unmapped = [
        _verbatim(r, retired=False)
        for r in sorted(swaps, key=lambda r: r["swap_id"])
        if r["net_id"] not in nets
        or r["instance_id"] not in refdes
        or r["pin_id"] not in pin_names
    ]
    retired = [
        _verbatim(r, retired=True)
        for r in sorted(retired_swaps, key=lambda r: r["swap_id"])
    ]
    rows = []
    if all_swaps:
        rows.append(
            {
                "snapshot_id": 1,
                "board_id": tables["pcb_boards"][0]["board_id"],
                "content_hash": None,
                "pins": pins,
                "prior": [],
                "meta": {
                    "source": "pcb_pin_swaps",
                    "swap_rows": len(swaps),
                    "unmapped": unmapped,
                    "retired_rows": len(retired),
                    "retired": retired,
                },
            }
        )
    tables["pcb_netlist_snapshots"] = rows
    return fixture


@pytest.fixture
def stale_ewod(host):
    """Read the captured v3 geometry and placement without expanding the recipe."""
    import gzip
    import json
    from pathlib import Path

    from precis_pcb.board_script import _deauth_pad

    slug = "ewod-dogfood-6-escape-regression"
    with gzip.open(
        Path("tests/fixtures/pcb/ewod-dogfood-6-replay-v1.json.gz"), "rt"
    ) as source:
        fixture = json.load(source)
    tables = _upgrade_legacy(fixture)["tables"]
    (generator,) = tables["pcb_generators"]
    (footprint,) = tables["pcb_local_footprints"]
    features = [
        {
            k: row[k]
            for k in ("ftype", "geom", "layer", "note", "rot")
            if row[k] is not None
        }
        for row in tables["pcb_features"]
    ]
    parts = {c["component_id"]: c for c in tables["pcb_components"]}
    pins = {p["pin_id"]: p for p in tables["pcb_pins"]}
    net_names = {n["net_id"]: n["name"] for n in tables["pcb_nets"]}
    refdes = {i["instance_id"]: i["refdes"] for i in tables["pcb_instances"]}
    components = []
    for inst in tables["pcb_instances"]:
        part = parts[inst["component_id"]]
        components.append(
            {
                **{
                    k: inst[k]
                    for k in ("refdes", "x", "y", "rot", "layer", "fixed", "roles")
                    if inst[k] is not None
                },
                "label": part["label"],
                "part": part["part_lcsc"],
                "footprint": part["footprint"],
                **part["meta"],
                "pins": [
                    {
                        k: p[k]
                        for k in ("name", "pad", "tags", "meta")
                        if p[k] is not None
                    }
                    for p in pins.values()
                    if p["component_id"] == inst["component_id"]
                ],
            }
        )
    recipe = {k: generator[k] for k in ("name", "generator", "params")}
    batch = {
        "generators": [recipe],
        "components": components,
        "nets": [
            {"name": n["name"], "class": n["net_class"]} for n in tables["pcb_nets"]
        ],
        "connections": [
            {
                "refdes": refdes[c["instance_id"]],
                "pin": pins[c["pin_id"]]["name"],
                "net": net_names[c["net_id"]],
            }
            for c in tables["pcb_netconns"]
        ],
        "net_classes": {r["name"]: r["rules"] for r in tables["pcb_net_classes"]},
        "features": [f for f in features if not f.get("note")],
        "footprints": [
            {
                **{
                    k: footprint[k]
                    for k in ("name", "pin_map", "courtyard", "centroid", "holes")
                },
                "pads": [_deauth_pad(p) for p in footprint["pads"]],
            }
        ],
        "meta": {"stackup_layers": tables["pcb_boards"][0]["stackup"]},
    }
    for fp in tables["part_footprints"]:
        host.catalog.put_footprint(fp["lcsc"], fp)
    saved = design_from_batch(slug, fixture["design"]["title"], batch)
    saved.generated = {
        "ARR1": {
            **{k: generator[k] for k in ("ledger", "refdes", "version")},
            "features": [f for f in features if f.get("note") == "generator:ARR1"],
            "measures": [],
        }
    }
    saved.fixed_copper = [
        {
            **r["geom"],
            **{
                k: r[k]
                for k in (
                    "ctype",
                    "layer",
                    "generator",
                    "generator_name",
                    "generator_version",
                    "envelope",
                )
            },
            "fixed": True,
            "net": net_names[r["net_id"]],
        }
        for r in tables["pcb_fixed_copper"]
    ]
    saved.last_place = fixture["design"]["meta"]["last_place"]
    saved.routes = {
        "last_route": fixture["design"]["meta"]["last_route"],
        "for": saved.revision(),
        "routes": {
            net_names[r["net_id"]]: {
                k: r[k]
                for k in ("tree", "topology", "layer_assign", "status", "fail", "meta")
            }
            for r in tables["pcb_routes"]
        },
        "copper": [
            {
                **r["geom"],
                "ctype": r["ctype"],
                "layer": r["layer"],
                "net": net_names[r["net_id"]],
            }
            for r in tables["pcb_copper"]
        ],
        "planes": [],
    }
    # The v3 replay predates solver hashes. An empty stamp keeps the
    # historical pin assignments without claiming a matching solver input.
    saved.snapshots = [
        {
            "pins": row["pins"],
            "prior": row["prior"],
            "meta": row["meta"],
            "content_hash": row["content_hash"] or "",
        }
        for row in tables["pcb_netlist_snapshots"]
    ]
    write_design(host.documents(), saved, expect=None)
    return slug


@pytest.fixture
def web_client(host, records, handler, tmp_path):
    with host_client(host, records, tmp_path, handler=handler) as client:
        yield client


@pytest.fixture
def secured_web_client(host, records, handler, tmp_path):
    with host_client(
        host, records, tmp_path, handler=handler, auth_required=True
    ) as client:
        yield client


@pytest.fixture
def host_hooks(host, records, monkeypatch):
    """Supply the memory host when core discovers a PCB hook by class."""
    from functools import partial

    from precis import dispatch
    from precis.handlers.checklist import ChecklistHandler

    lock_definition = ChecklistHandler._lock_definition

    def lock(checklist_id, conn):
        # MemoryRecords.atomic already holds the shared writer lock.
        if conn is not records:
            lock_definition(checklist_id, conn)

    monkeypatch.setattr(ChecklistHandler, "_lock_definition", staticmethod(lock))
    lookup = dispatch.kind_hook

    def bound(kind, method):
        hook = lookup(kind, method)
        if kind == "pcb" and method in {
            "checklist_bridge",
            "checklist_default_applies",
            "drc_clean_verdict",
        }:
            return partial(hook, host=host)
        return hook

    monkeypatch.setattr(dispatch, "kind_hook", bound)


@pytest.fixture
def review_job(run_job):
    def run(number, **params):
        events = run_job("pcb_review", number, **params)["events"]
        return (
            [
                e["text"]
                for e in events
                if e["call"] == "append_chunk" and e["kind"] == "job_summary"
            ],
            [e["message"] for e in events if e["call"] == "record_failure"],
        )

    return run


@pytest.fixture
def model_answer(host, monkeypatch):
    """Answer through the host model interface and retain its request log."""
    from tests.test_pcb_review_job import _Model

    ask = host.models.ask

    def install(answer):
        model = _Model(answer)

        def reply(**request):
            host.models.answers.append(model(SimpleNamespace(**request)))
            return ask(**request)

        monkeypatch.setattr(host.models, "ask", reply)
        return model

    return install


@pytest.fixture
def topo_bench_job(handler, records, run_job, job_reader, monkeypatch):
    """Run the benchmark's one-board path with document measurements and memory jobs."""
    from time import monotonic

    from tests.fixtures.pcb import topo_bench as bench

    def drain(rows, parent):
        (job,) = [
            j
            for j in rows.recent_refs(["job"], parent_id=parent, limit=None)
            if Tag.closed("STATUS", "queued") in rows.tags_for(j.id)
        ]
        start = monotonic()
        run_job("pcb_place", job.id)
        (status,) = [t.value for t in rows.tags_for(job.id) if t.prefix == "STATUS"]
        return job.id, status, monotonic() - start

    measure = bench._measure

    def measure_documents(rows, pcb, slug, wall):
        target, ref = pcb._read_target(slug)
        reader = job_reader(ref.id)
        # A document has one board; the benchmark asks for its identity.
        reader.pcb_ensure_board = reader.pcb_board_ref_id
        target.store = reader
        return measure(reader, target, slug, wall)

    monkeypatch.setattr(bench, "_measure", measure_documents)
    return lambda slug, **options: bench._topo_side(
        records, handler, slug, drain=drain, **options
    )


@pytest.fixture
def host_runtime(handler):
    # Core dispatch can run statelessly. The registered PCB handler keeps
    # its own records hub, including for writes performed through MCP.
    hub = Hub(store=None)
    hub.register_handler("pcb", handler)
    return PrecisRuntime(config=PrecisConfig(), hub=hub)


@pytest.fixture
def mcp(host_runtime):
    return host_runtime.dispatch


@pytest.fixture
def mcp_runtime(host_runtime, monkeypatch):
    from precis import server
    from precis.tools import core

    monkeypatch.setattr(server, "_runtime", host_runtime)
    monkeypatch.setattr(core, "_runtime", host_runtime)
    return host_runtime


@contextmanager
def edit_design(host, slug):
    docs = host.documents()
    loaded = load_design(docs, slug)
    before = loaded.revision()
    yield loaded
    write_design(docs, loaded, expect=before)


def set_routes(host, slug, *, copper=(), routes=None):
    with edit_design(host, slug) as loaded:
        loaded.routes = {
            "for": loaded.revision(),
            "copper": list(copper),
            "planes": [],
            "routes": routes or {},
        }


def fill_catalog(host, catalog, records=None, *, catalog_seeds=None):
    for row in catalog["availability"]:
        number = row["part_lcsc"]
        if row["basic"] is not None:
            host.catalog.parts[number] = {
                **(catalog_seeds or {}).get(number, {}),
                **row,
            }
        if records is not None and (pid := records.part_ref_id(number)) is not None:
            host.catalog.records[number] = pid
    host.catalog.footprints.update(
        {k: v for k, v in catalog["footprints"].items() if v is not None}
    )


def recording_host(meta, records, *, catalog_seeds=None):
    host = MemoryHost(first_number=meta["ref_id"] or 1)
    fill_catalog(host, meta["catalog"], records, catalog_seeds=catalog_seeds)
    return host


@pytest.fixture
def catalog(host, records):
    """The resistor catalogue and footprint-cache hit/miss used by the port cases."""
    from tests.test_pcb_datasheet_pull import _catalog_row
    from tests.test_pcb_footprint_cache import _ROW

    rows = [dict(_catalog_row(n, None), part_lcsc=f"C{n}") for n in (25900, 1525)]
    rows.append(dict(part_lcsc="CREAL1", basic=False, stock=5))
    fill_catalog(host, {"availability": rows, "footprints": {"CREAL1": deepcopy(_ROW)}})
    for row in rows:
        number = row["part_lcsc"]
        records.ensure_part_ref(number)
        host.catalog.refreshes[number] = "hit"
    host.catalog.refreshes["C999999"] = "miss"
    return host.catalog


@pytest.fixture
def import_edit(host, records):
    from precis_pcb.design_web import ImportEdit

    return lambda slug: ImportEdit.open(host, records, slug)


@pytest.fixture
def import_epro(import_edit):
    from precis_pcb.ingest import pcb_epro

    def load(data, *, slug, **options):
        return pcb_epro.import_epro(import_edit(slug), data, slug=slug, **options)

    return load


@pytest.fixture
def seed_parts(host):
    """Populate the host catalogue with normalized part rows."""

    def seed(rows):
        for row in rows:
            host.catalog.parts[row["lcsc"]] = deepcopy(row)

    return seed


@pytest.fixture
def pending_pulls(host, handler):
    """Observe the C-numbers the datasheets op submits, including reused jobs."""

    def read(slug, *, force=False):
        with pytest.MonkeyPatch.context() as patch:
            queue = Mock(wraps=host.jobs.queue)
            patch.setattr(host.jobs, "queue", queue)
            handler.put(id=slug, args={"op": "datasheets", "force": force})
        return [
            call.kwargs["params"]["lcsc"]
            for call in queue.call_args_list
            if call.kwargs["job_type"] == "datasheet_pull"
        ]

    return read


@pytest.fixture
def tiny_import(import_epro):
    from tests.test_pcb_epro_import import _zip

    return import_epro(_zip(), slug="epro-import-1", title="Tiny")
