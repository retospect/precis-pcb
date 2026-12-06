"""Record the remaining database handler writes, including their other targets."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from precis import file_links, secrets
from precis.dispatch import Hub
from precis.jobs.checklist_sync import sync_all
from precis.store import Store
from precis_pcb import footprint
from precis_pcb.checklists import checklists_dir
from precis_pcb.docstore import DirectoryStore
from precis_pcb.export_files import _plain, export_design, export_retired
from precis_pcb.handler import PcbHandler
from precis_pcb.ingest.pcb_epro import import_epro
from tests.port_puts import _catalog, _jobs, _seed_routes
from tests.port_reads import DESIGNS
from tests.port_writes import _put, write_answer
from tests.test_pcb_datasheet_pull import _design as resistor_design
from tests.test_pcb_epro_import import _zip as tiny_epro
from tests.test_pcb_export_files import _track
from tests.test_pcb_footprint_op import _fake_footprint
from tests.test_pcb_handler import _quest_ref_id
from tests.test_pcb_op_idempotent import _STACKUP
from tests.test_pcb_order import _ADDRESS, _TWO_PAD, _FakeOrderClient
from tests.test_pcb_order import _DESIGN as ORDER_BOARD
from tests.test_pcb_order import _install as install_order_client
from tests.test_pcb_pad_op import _design as pad_design
from tests.test_pcb_part_bind_op import _bind_footprint, _generic_design, _seed_part
from tests.test_pcb_pin_edit_ops import _design_with

Call = tuple[str, dict[str, Any]]


@dataclass(frozen=True)
class OpCase:
    name: str
    op: str
    design: str | None
    calls: tuple[Call, ...]
    refused: bool = False


def _op(op: str, **args: Any) -> Call:
    return "put", _put(op, **args)


def _case(name, design, *calls, refused=False, op=None):
    verb, kw = calls[0]
    return OpCase(
        name, op or kw.get("args", {}).get("op", verb), design, calls, refused
    )


def _fork(name, *, dry_run=False):
    slug = f"op-{name}"
    target = slug + "-copy"
    fork = ("put", {"id": target, "args": {"op": "fork", "from": slug}})
    if dry_run:
        fork[1]["args"]["dry_run"] = True
        return _case(name, "routed", fork)
    edit = ("put", {"id": target, "args": {"op": "rip", "net": "SIG"}})
    return _case(name, "routed", fork, edit)


def _import(name, *, report):
    slug = f"op-{name}"
    args = {"op": "import_epro", "source": f"export:{slug}"}
    if report:
        args["report"] = True
    return _case(
        name, None, ("put", {"id": slug + "-copy", "args": args}), refused=not report
    )


_ANNOTATE = _op(
    "pins", refdes="U1", pins=[{"name": "VDD", "etype": "power_in", "rail": "vcc"}]
)
_TAG = ("put", {"tags": ["prototype"]})
_UNTAG = ("put", {"untags": ["prototype"]})

OPS = [
    # test_pcb_part_bind_op: placed resistor re-bind, bulk bind, malformed number.
    # test_pcb_pin_edit_ops: a rename on the changed component retains its net.
    _case(
        "001-part-swap-rename",
        None,
        _op("part", refdes="R1", part="C9004"),
        _op("pin_rename", refdes="R1", pin="1", to="SENSE"),
    ),
    _case(
        "002-part-bulk",
        None,
        _op(
            "part",
            moves=[
                {"refdes": "R1", "part": "C9001", "label": "Sense", "value": "10k"},
                {"refdes": "R2", "part": "C9002"},
            ],
        ),
    ),
    _case(
        "003-part-bad-number",
        "routed",
        _op("part", refdes="U1", part="100k 0402"),
        refused=True,
    ),
    # test_pcb_op_idempotent's segment pin, on a realized route and on a
    # net without a route row. Reverse the segment to replace its prior side.
    _case(
        "004-pin-side-replace",
        "routed",
        _op("pin_side", net="SIG", a="U1.SIG", b="U2.SIG", side=1),
        _op("pin_side", net="SIG", a="U2.SIG", b="U1.SIG", side=-1),
    ),
    _case(
        "005-pin-side-new",
        "routed",
        _op("pin_side", net="GND", a="U1.GND", b="U2.GND", side=-1),
    ),
    _case(
        "006-pin-side-unknown",
        "routed",
        _op("pin_side", net="NOPE", a="U1.SIG", b="U2.SIG", side=1),
        refused=True,
    ),
    # test_pcb_pin_annotate: set, explicitly clear and miss an existing pin.
    _case("007-pins-annotate", "placed", _ANNOTATE),
    _case(
        "008-pins-clear",
        "placed",
        _ANNOTATE,
        _op("pins", refdes="U1", pins=[{"name": "VDD", "etype": None, "rail": None}]),
    ),
    _case(
        "009-pins-unknown",
        "placed",
        _op("pins", refdes="U1", pins=[{"name": "VCC"}]),
        refused=True,
    ),
    # test_pcb_pin_edit_ops and test_pcb_op_idempotent: connected and
    # unconnected pins, removing an ad-hoc pin versus a footprint pad.
    _case(
        "010-pin-rename-connected",
        "crossed",
        _op("pin_rename", refdes="A", pin="1", to="X1"),
    ),
    _case(
        "011-pin-rename-unconnected",
        "placed",
        _op("pin_rename", refdes="U1", pin="SPARE", to="SPARE2"),
    ),
    _case(
        "012-pin-rename-occupied",
        "placed",
        _op("pin_rename", refdes="U1", pin="AUX", to="SIG"),
        refused=True,
    ),
    _case(
        "013-pin-remove-connected", "crossed", _op("pin_remove", refdes="A", pin="1")
    ),
    _case(
        "014-pin-remove-unconnected", None, _op("pin_remove", refdes="U1", pin="BOGUS")
    ),
    _case(
        "015-pin-remove-real",
        "placed",
        _op("pin_remove", refdes="U1", pin="SPARE"),
        refused=True,
    ),
    # test_pcb_pad_op: move a land, add/remove an effective NPTH, reject
    # ambiguous pad/hole addressing. The check sees the changed routed design.
    _case(
        "016-pad-edit-check",
        "routed",
        _op("pad", refdes="U1", pad="1", dx=-0.2, dy=-0.1),
        _op("check", fresh=True),
    ),
    _case(
        "017-pad-hole",
        "routed",
        _op("pad", refdes="U1", hole="add", x=4.5, y=8.0, drill=0.6),
        _op("pad", refdes="U1", hole="1", remove=True),
    ),
    _case(
        "018-pad-ambiguous",
        "routed",
        _op("pad", refdes="U1", pad="1", hole="add", x=0.5, y=1.0, drill=0.6),
        refused=True,
    ),
    # test_pcb_mounts: default nuts, replacement radius, radius smaller than the hardware.
    _case("019-corner-nuts", "placed", _op("corner_nuts")),
    _case(
        "020-corner-nuts-resize",
        "placed",
        _op("corner_nuts"),
        _op("corner_nuts", radius_mm=6.0),
    ),
    _case(
        "021-corner-nuts-edge",
        "placed",
        _op("corner_nuts", radius_mm=2.0),
        refused=True,
    ),
    # test_pcb_stackup_op and test_pcb_locks: edit the priority of the plane
    # just declared in layers, apply a preset, refuse to strand an existing plane.
    _case(
        "022-stackup-plane",
        "routed",
        _op("stackup", layers=_STACKUP),
        _op("plane_net", layer="In1.Cu", net="GND", priority=3),
    ),
    _case("023-stackup-preset", "routed", _op("stackup", preset="4l-top-only")),
    _case("024-stackup-stranded", "placed", _op("stackup", preset="2l"), refused=True),
    # test_pcb_footprint_op: a bulk cache miss on placed parts and id-less
    # authoring. Only the EasyEDA fetch seam is replaced.
    _case(
        "025-footprint-missing",
        None,
        _op("footprint", missing=True),
        _op("footprint", part="C222222", force=True),
    ),
    _case(
        "026-footprint-author",
        None,
        (
            "put",
            {
                "id": None,
                "args": {
                    "op": "footprint",
                    "part": "C900003",
                    "footprint": {
                        "pads": [
                            {"pin": "1", "shape": "rect", "x": 0.0, "y": 0.0, "w": 0.5}
                        ]
                    },
                },
            },
        ),
    ),
    _case("027-footprint-no-parts", "routed", _op("footprint"), refused=True),
    # test_pcb_fork and test_pcb_export_files: independently editable copy,
    # row-count preview, missing source argument.
    _fork("028-fork-edit"),
    _fork("029-fork-preview", dry_run=True),
    _case("030-fork-no-source", "routed", _op("fork"), refused=True),
    # test_pcb_order: real payload builder with the recording supplier client.
    _case("031-order-quote", None, _op("order")),
    _case(
        "032-order-cart",
        None,
        _op(
            "order",
            dry_run=False,
            confirm="add-to-cart",
            qty=10,
            shipping_address=_ADDRESS,
            shipping_method="std",
        ),
    ),
    _case(
        "033-order-confirm",
        None,
        _op("order", dry_run=False, shipping_address=_ADDRESS),
        refused=True,
    ),
    # test_pcb_epro_export and test_pcb_epro_intake_report: fresh and update
    # census of the committed tiny fixture, plus the refused lossy copy.
    _import("034-import-epro-fresh", report=True),
    _import("035-import-epro-update", report=True),
    _import("036-import-epro-copy", report=False),
    # test_pcb_review_job: broad and single-item queues on synced checklists.
    _case("037-review-page", "placed", _op("review", page_size=5)),
    _case("038-review-item", "placed", _op("review", item="current-budget-per-rail")),
    _case(
        "039-review-unknown", "placed", _op("review", item="no-such-item"), refused=True
    ),
    # test_pcb_datasheet_pull: newly needed pull and retry of a failed part.
    _case("040-datasheets-pending", None, _op("datasheets")),
    _case("041-datasheets-force", None, _op("datasheets", force=True)),
    _case("042-datasheets-no-board", None, _op("datasheets"), refused=True),
    # test_pcb_batch_door: mint a ref-bound link, refuse other write fields.
    _case("043-batch-upload-link", "placed", _op("batch_upload_link")),
    _case(
        "044-batch-upload-link-title",
        "placed",
        ("put", {"args": {"op": "batch_upload_link"}, "title": "Changed"}),
        refused=True,
    ),
    # test_pcb_export_files: reasoned retirement, slug reuse and plain delete.
    _case(
        "045-delete-recreate",
        "routed",
        ("delete", {"reason": "start over"}),
        ("put", {"title": "Replacement"}),
    ),
    _case("046-delete", "placed", ("delete", {})),
    _case("047-delete-missing", None, ("delete", {}), refused=True),
    # test_pcb_handler.test_pcb_link_serves_round_trip and its default relation.
    # Resolve the fixture quest number once and record the actual keyword arguments.
    _case(
        "048-link-serves-remove",
        "routed",
        ("link", {"target": "quest:{id}", "rel": "serves"}),
        ("link", {"target": "quest:{id}", "rel": "serves", "mode": "remove"}),
    ),
    _case("049-link-related", "routed", ("link", {"target": "quest:{id}"})),
    _case("050-link-missing-target", "routed", ("link", {}), refused=True),
    # port_puts' changed title and tags, without a batch. _put also applies
    # an empty batch with only an id, using the slug as the default title.
    _case("051-title-create", None, ("put", {"title": "First board"}), op="title"),
    _case(
        "052-title-change", "routed", ("put", {"title": "Revised board"}), op="title"
    ),
    _case(
        "053-title-no-id",
        None,
        ("put", {"id": "", "title": "First board"}),
        op="title",
        refused=True,
    ),
    _case("054-tags-create", None, _TAG, op="tags"),
    _case(
        "055-tags-add",
        "placed",
        ("put", {"tags": ["prototype", "assembly"]}),
        op="tags",
    ),
    _case(
        "056-tags-invalid",
        "placed",
        ("put", {"tags": ["STATUS:bogus"]}),
        op="tags",
        refused=True,
    ),
    _case("057-untags-remove", "routed", _TAG, _UNTAG, op="untags"),
    _case(
        "058-untags-mixed",
        "routed",
        _TAG,
        ("put", {"untags": ["prototype", "assembly"]}),
        op="untags",
    ),
    _case(
        "059-untags-invalid",
        "placed",
        ("put", {"untags": ["STATUS:bogus"]}),
        op="untags",
        refused=True,
    ),
    _case("060-bare-create", None, ("put", {}), op="bare"),
    _case(
        "061-bare-reset-title",
        "routed",
        ("put", {"title": "Working title"}),
        ("put", {}),
        op="bare",
    ),
    _case("062-bare-no-id", None, ("put", {"id": ""}), op="bare", refused=True),
    # test_import_epro_refuses_a_bad_source: the handler names the file-import CLI.
    _case(
        "063-import-epro-file",
        None,
        _op("import_epro", source="tiny.epro2"),
        refused=True,
    ),
]


LEFT_OUT = {
    "note": "The ledger is written by the web and argue paths. PcbHandler.put has no note writer.",
    "log": "The log reads ref events. PcbHandler.put has no log-entry writer.",
    "import_epro.file": "A file import writes through CLI/web ingest. The handler only accepts export:<slug>.",
}


def op_answer(handler: PcbHandler, slug: str, call: Call) -> str:
    verb, kw = deepcopy(call)
    target = kw.pop("id", slug)
    op = kw.get("args", {}).get("op")
    with pytest.MonkeyPatch.context() as patch:
        if op == "order":
            install_order_client(patch, _FakeOrderClient())
        if op == "footprint":
            patch.setattr(footprint, "_easyeda_fetch", lambda number: _fake_footprint())
        if op == "batch_upload_link":
            # test_pcb_batch_door's staging and signer, with a fixed, expired
            # clock and path-only URL regardless of the recorder's configuration.
            with TemporaryDirectory() as work:
                stage = Path(work) / "staging"
                stage.mkdir()
                patch.setenv("PRECIS_UPLOAD_STAGING", str(stage))
                patch.setenv("PRECIS_WATCH_INBOX", str(Path(work) / "inbox"))
                patch.setattr(
                    secrets,
                    "get_secret",
                    lambda name, **kw: (
                        "door-test-key" if name == file_links.FILE_LINK_SECRET else None
                    ),
                )
                patch.setattr(
                    file_links, "mint", partial(file_links.mint, now=946684800)
                )
                return write_answer(handler, target, kw, verb=verb)
        return write_answer(handler, target, kw, verb=verb)


def _prepare(handler, case, slug, calls):
    store = handler.store
    if case.design is not None:
        DESIGNS[case.design](handler, slug=slug)

    if case.op == "part" and not case.refused:
        board = _generic_design()
        swap = case.name == "001-part-swap-rename"
        for number in ("C9003", "C9004") if swap else ("C9001", "C9002"):
            _seed_part(store, number)
            fp = _bind_footprint()
            if number == "C9004":
                # The replacement calls its first pad SENSE. The swap keeps
                # the old pin and its connection for the rename to correct.
                fp["pin_map"]["1"]["name"] = "SENSE"
            store.part_footprint_put(number, fp)
        if swap:
            board["components"][0]["part"] = "C9003"
        handler.put(id=slug, args=board)
        _seed_routes(store, store.get_ref(kind="pcb", id=slug).id)
    elif case.name == "014-pin-remove-unconnected":
        board = _design_with([])
        board["components"][0]["pins"].append({"name": "BOGUS"})
        handler.put(id=slug, args=board)
    elif case.name == "025-footprint-missing":
        board = pad_design(placed=True, two=True)
        board["components"][1]["part"] = "C222222"
        handler.put(id=slug, args=board)
        _seed_routes(store, store.get_ref(kind="pcb", id=slug).id)
    elif case.op == "order":
        handler.put(id=slug, args=deepcopy(ORDER_BOARD))
        for number in ("C1525", "C25900"):
            store.part_footprint_put(number, _TWO_PAD)
        # Routed copper in the Gerber sent to the fake supplier.
        ref_id = store.get_ref(kind="pcb", id=slug).id
        board_id = store.pcb_ensure_board(ref_id)
        track = _track(store.pcb_net_ids(ref_id)["GND"], 7.0)
        track["geom"]["segments"] = [
            {"shape": "line", "start": [10, 7], "end": [12, 7]}
        ]
        store.pcb_routes_write(ref_id, board_id, {"GND": {"status": "realized"}})
        store.pcb_copper_replace(board_id, [track])
    elif case.op == "import_epro" and calls[0][1]["args"]["source"].startswith(
        "export:"
    ):
        src = import_epro(store, tiny_epro(), slug=slug, title="Tiny")
        if case.name == "035-import-epro-update":
            # The update census requires the UUID of this very export.
            build = handler.epro_build(src.ref_id)
            assert build is not None
            import_epro(store, build.blob, slug=slug + "-copy", title="Earlier import")
            calls[0][1]["args"]["source"] = f"export:pb{src.ref_id}"
    elif case.op == "review":
        assert sync_all(store, src_dir=checklists_dir())["status"] == "ok"
    elif case.op == "datasheets" and not case.refused:
        force = calls[0][1]["args"].get("force")
        # Distinct idempotency keys. Seed the BOM directly so the batch
        # handler's automatic enqueue does not consume the op's first pull.
        number = "C9112" if force else "C9111"
        _seed_part(store, number)
        store.pcb_apply(
            slug=slug, title=slug, nets=[], connections=[], **resistor_design(number)
        )
        if force:
            store.update_ref(
                store.ensure_part_ref(number),
                meta_patch={
                    "datasheet_pull": {
                        "status": "failed",
                        "reason": "no_url",
                        "at": "2000-01-01T00:00:00Z",
                    }
                },
            )
    elif case.op == "link" and not case.refused:
        target = f"quest:{_quest_ref_id(store)}"
        for _, kw in calls:
            kw["target"] = target


def _snapshot(store, folder, slugs, ref_ids):
    """Keep earlier identities even after a new board takes a retired slug."""
    docs = DirectoryStore(folder, create=True)
    for slug in slugs:
        ref = store.get_ref(kind="pcb", id=slug, include_deleted=True)
        if ref is not None:
            ref_ids[ref.id] = slug
    for number in ref_ids:
        ref = store.get_ref(kind="pcb", id=number, include_deleted=True)
        if ref.retired_at is not None:
            export_retired(store, docs, number)
        else:
            export_design(store, docs, ref.slug)
    return docs


def _part_numbers(store, ref_ids, calls):
    numbers = {
        row["part_lcsc"]
        for number in ref_ids
        for row in store.pcb_load(number)["instances"]
        if row.get("part_lcsc")
    }
    for _, kw in calls:
        args = kw.get("args", {})
        for item in [args, *args.get("moves", [])]:
            number = item.get("part")
            if number and number.startswith("C") and number[1:].isdigit():
                numbers.add(number)
    return sorted(numbers)


def dump_ops(store: Store, out: Path) -> None:
    for case in OPS:
        handler = PcbHandler(hub=Hub(store=store))
        slug = f"op-{case.name}"
        root = out / case.name
        calls = deepcopy(case.calls)
        _prepare(handler, case, slug, calls)
        slugs = sorted({slug} | {kw["id"] for _, kw in calls if kw.get("id")})
        ref_ids: dict[int, str] = {}
        before = _snapshot(store, root / "before", slugs, ref_ids)
        parts = _part_numbers(store, ref_ids, calls)
        meta = {
            "slug": slug,
            "ref_ids": ref_ids,
            "calls": calls,
            "catalog": _catalog(store, parts=parts),
            "jobs": [],
        }
        answers = root / "answers"
        answers.mkdir(exist_ok=True)
        for i, call in enumerate(calls, 1):
            prior = {
                row["ref_id"] for number in ref_ids for row in _jobs(store, number)
            }
            body = op_answer(handler, slug, call)
            (answers / f"{i}.txt").write_bytes(body.encode("utf-8"))
            assert body.startswith("REFUSED ") == (case.refused and i == len(calls)), (
                case.name,
                i,
                body,
            )
            after = _snapshot(store, root / "after" / str(i), slugs, ref_ids)
            if case.op == "fork":
                names = before.names(slug + "/")
                assert after.names(slug + "/") == names and all(
                    after.revision(n) == before.revision(n) for n in names
                ), (case.name, i, "fork source changed")
            jobs = [
                row
                for number in ref_ids
                for row in _jobs(store, number)
                if row["ref_id"] not in prior
            ]
            meta["jobs"].append(jobs)
            if case.op == "footprint" and not case.refused:
                # The design-free write has no board on which to observe the new cache row.
                meta.setdefault("catalog_after", []).append(
                    _catalog(store, parts=parts)
                )
        # ref_id is the original board for port_reads.documents_host. ref_ids
        # includes every identity, including both owners of a reused slug.
        meta["ref_id"] = next((n for n, s in ref_ids.items() if s == slug), None)
        (root / "meta.json").write_text(
            json.dumps(_plain(meta), sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )


# Calls with inputs owned by the host rather than the design.
OP_LIVE_ONLY = {
    ("016-pad-edit-check", 2): "recent_refs reads pin assignments for the check.",
    ("028-fork-edit", 1): "links_for reads outbound links copied to the new design.",
    ("029-fork-preview", 1): "links_for counts the source's outbound links.",
    (
        "037-review-page",
        1,
    ): "checklist_get, items, assignments and verdicts determine the review queue.",
    (
        "038-review-item",
        1,
    ): "checklist_get, items, assignments and verdicts determine the review queue.",
    (
        "039-review-unknown",
        1,
    ): "checklist items determine the available choices in the refusal.",
    (
        "040-datasheets-pending",
        1,
    ): "Part records hold pulls and datasheet links. recent_refs reads pending jobs.",
    (
        "041-datasheets-force",
        1,
    ): "Part records hold the previous failed pull. recent_refs reads pending jobs.",
    (
        "048-link-serves-remove",
        1,
    ): "get_ref resolves the quest and add_link_or_propose writes the edge.",
    (
        "048-link-serves-remove",
        2,
    ): "get_ref resolves the quest and remove_link removes the edge.",
    (
        "049-link-related",
        1,
    ): "get_ref resolves the quest and add_link_or_propose writes the edge.",
    ("054-tags-create", 1): "add_tag attaches the tag to the host record.",
    ("055-tags-add", 1): "add_tag attaches the tags to the host record.",
    ("057-untags-remove", 1): "add_tag attaches the tag to the host record.",
    ("057-untags-remove", 2): "remove_tag removes the tag from the host record.",
    ("058-untags-mixed", 1): "add_tag attaches the tag to the host record.",
    ("058-untags-mixed", 2): "remove_tag acts on the tags held by the host record.",
}

OP_OPEN = {
    ("016-pad-edit-check", 2): (
        "pcb_copper_list reads tracks without ORDER BY. The export sorts copper "
        "by canonical JSON. The check lists the two B.Cu connectivity witnesses "
        "in opposite order in its answer and saved finding."
    ),
}

OP_DIFFERS = {
    ("016-pad-edit-check", 2): {"new_run", "baseline_revisions"},
    ("028-fork-edit", 1): {"fork_time"},
    ("028-fork-edit", 2): {"fork_time"},
    ("032-order-cart", 1): {"order_time"},
    # The database gives a design put under a deleted slug a new record.
    # On documents the host keeps the thing of the slug (identity None).
    ("045-delete-recreate", 2): {"same_thing"},
    ("037-review-page", 1): {"job_id"},
    ("038-review-item", 1): {"job_id"},
}
