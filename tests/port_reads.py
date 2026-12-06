"""Record database answers alongside the documents of the same board."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from precis.dispatch import Hub
from precis.errors import PrecisError
from precis.store import Store
from precis_geom import trace, trace_schema
from precis_pcb.docstore import DirectoryStore, Write
from precis_pcb.export_files import _plain, export_design
from precis_pcb.handler import PcbHandler
from tests.host_memory import MemoryHost
from tests.test_pcb_declared_pins import _mini_design
from tests.test_pcb_ewod_capability_map import _array_args
from tests.test_pcb_export_files import _track
from tests.test_pcb_footprint_cache import _ROW, _batch
from tests.test_pcb_frames_view import _E2E_SCRIPT
from tests.test_pcb_handler import (
    _CROSSED,
    _client_state_design,
    _quest_ref_id,
    _topo_files,
    _topo_job,
)
from tests.workspaces._script import load_script


def _unplaced(handler: PcbHandler, slug: str = "judge-unplaced") -> str:
    # test_pcb_footprint_cache's two unplaced parts, one cache hit and one miss.
    batch = _batch()
    # Fresh catalogue rows, as in test_pcb_part_live, keep the availability
    # read local and give the judge the same catalogue that goes into meta.json.
    handler.store.parts_import(
        [{"lcsc": c["part"], "stock": 5} for c in batch["components"]]
    )
    handler.put(id=slug, args=batch)
    handler.store.part_footprint_put("CREAL1", _ROW)
    return slug


def _placed(handler: PcbHandler, slug: str = "judge-placed") -> str:
    # The MINI8 pair and outline from test_pcb_declared_pins, with the
    # inspectable polygon from test_pcb_pinout and measure from test_pcb_export_files.
    batch = _mini_design()
    batch["footprints"] = [
        {
            **batch["footprints"][0],
            "graphics": [
                {
                    "kind": "polygon",
                    "layer": "F.SilkS",
                    "width_mm": 0.1,
                    "points": [[-3, -2], [4, -2], [4, 2], [-3, -2]],
                }
            ],
        }
    ]
    batch["measures"] = [
        {
            "metric": "separation",
            "goal": 10.0,
            "strength": "soft",
            "operands": [{"refdes": "U1"}, {"refdes": "U2"}],
            "reason": "keep the two apart",
        }
    ]
    handler.put(id=slug, args=batch)
    # test_pcb_stackup_op's two-signal stackup, grounding its inner plane.
    handler.put(
        id=slug,
        args={
            "op": "stackup",
            "layers": [
                {"name": "F.Cu", "role": "signal"},
                {"name": "In1.Cu", "role": "plane", "plane_net": "GND"},
                {"name": "In2.Cu", "role": "signal"},
                {"name": "B.Cu", "role": "signal"},
            ],
        },
    )
    ref = handler.store.get_ref(kind="pcb", id=slug)
    # The note writer used by test_pcb_export_files and the linked quest
    # from test_pcb_handler.test_pcb_link_serves_round_trip.
    handler.store.pcb_note_insert(ref.id, name="q1", kind="question", body="Why B.Cu?")
    handler.link(id=slug, target=f"quest:{_quest_ref_id(handler.store)}", rel="serves")
    handler.put(id=slug, args={"op": "check"})
    return slug


def _routed(handler: PcbHandler, slug: str = "judge-routed") -> str:
    # The realized SIG row and the two B.Cu tracks from test_pcb_export_files._full.
    # This is the router's stored output, so no worker or solver is needed.
    handler.put(id=slug, args=_mini_design())
    store = handler.store
    ref = store.get_ref(kind="pcb", id=slug)
    board_id = store.pcb_ensure_board(ref.id)
    net_id = store.pcb_net_ids(ref.id)["SIG"]
    # The sketch view consumes endpoint records (test_pcb_idempotency).
    # B.Cu is layer 3 on the MINI8 board's four-layer stackup.
    segment = {"a": "U1.SIG", "b": "U2.SIG"}
    store.pcb_routes_write(
        ref.id,
        board_id,
        {
            "SIG": {
                "status": "realized",
                "tree": [segment],
                "layer_assign": [{**segment, "layer": 3}],
            }
        },
    )
    store.pcb_copper_replace(board_id, [_track(net_id, 9.0), _track(net_id, 8.0)])
    store.pcb_last_route_merge(ref.id, {"realized": 1, "failed": 0})
    store.pcb_set_board_phase(ref.id, "routed")
    store.append_event(
        ref.id, source="job", event="route", payload={"realized": 1}, duration_ms=12
    )
    handler.put(id=slug, args={"op": "check"})
    return slug


def _generated(handler: PcbHandler, slug: str = "judge-generated") -> str:
    # test_pcb_ewod_capability_map's single 3x3 EWOD array.
    handler.put(id=slug, args=_array_args(grid=[3, 3]))
    return slug


def _crossed(handler: PcbHandler, slug: str = "judge-crossed") -> str:
    # test_pcb_handler's crossing airwires and its stored topo-job fixture.
    handler.put(id=slug, args=_CROSSED)
    ref = handler.store.get_ref(kind="pcb", id=slug)
    _topo_job(handler.store, ref.id, _topo_files(crossings=0))
    return slug


def _channels(handler: PcbHandler, slug: str = "judge-channels") -> str:
    # test_pcb_handler.test_route_status_client_states has all three client states.
    handler.put(id=slug, args=_client_state_design(with_unmatched=True))
    return slug


def _script(handler: PcbHandler, slug: str = "judge-script") -> str:
    # test_pcb_frames_view.test_put_trace_binds_the_run_end_to_end.
    with tempfile.TemporaryDirectory() as work:
        script = load_script(Path(work), _E2E_SCRIPT)
        with trace.run(work_root=Path(work)) as run:
            board = script.build()
            doc = run.dump()
    handler.put(id=slug, args={**board.to_batch(), "trace": trace_schema.dumps(doc)})
    return slug


DESIGNS = {
    "unplaced": _unplaced,
    "placed": _placed,
    "routed": _routed,
    "generated": _generated,
    "crossed": _crossed,
    "channels": _channels,
    "script": _script,
}


@dataclass(frozen=True)
class Case:
    design: str
    id: str = ""
    view: str | None = None
    args: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        # Keep CASES in recording order. Append new cases to retain the numbers.
        suffix = self.id.lstrip("#@-")
        return f"{CASES.index(self) + 1:03}-{self.view or 'default'}" + (
            f"-{suffix}" if suffix else ""
        )


# The same calls on either side of placement, including the unplaced
# proximity refusal. Bare slug, #part and @net are distinct get paths.
CASES = [
    case
    for design, net in (("unplaced", "N1"), ("placed", "GND"))
    for case in (
        Case(design),
        Case(design, "#U1"),
        Case(design, f"@{net}"),
        *(
            Case(design, view=view)
            for view in (
                "availability",
                "bom",
                "cpl",
                "netlist",
                "dsn",
                "mechanical",
                "gerber",
                "fab",
                "crossings",
                "ratsnest",
                "feasibility",
                "measures",
                "drc",
                "check",
                "placement",
                "stackup",
                "planes",
                "congestion",
                "route-status",
                "channel-map",
                "notes",
                "log",
                "raw",
                "links",
                "frames",
                "footprints",
                "svg",
                "schematic",
            )
        ),
        Case(design, view="epro", args={"allow_synthesized": True, "verify": True}),
        Case(design, view="proximity", args={"a": "U1", "b": "U2"}),
        Case(design, view="trace", args={"net": net}),
        Case(design, "#U1", "footprint"),
        Case(design, "#U1", "pinout"),
        Case(
            design,
            "#U1",
            "pinout-preview",
            {"pins": [{"name": "A" if design == "unplaced" else "SIG", "pad": "1"}]},
        ),
        Case(design, view="wire", args={"net": net}),
        Case(design, view="part", args={"refdes": "U1"}),
        Case(design, view="layer", args={"layer": "F.Cu"}),
        Case(design, view="snippet", args={"bbox": [-15, -15, 15, 15]}),
    )
]

CASES += [
    # The text exporters take a destination directory. Use the same
    # temp-root confinement as the handler, including on the recording host.
    *(
        Case(
            "routed",
            view=view,
            args={"dir": str(Path(tempfile.gettempdir()) / "judge-routed")},
        )
        for view in ("bom", "cpl", "netlist", "dsn", "mechanical")
    ),
    Case("unplaced", view="footprints", args={"format": "json"}),
    Case("unplaced", view="capability"),
    Case("unplaced", view="topo", args={"run": "latest"}),
    Case("placed", view="links", args={"limit": 1}),
    Case("placed", view="schematic", args={"focus": "U1", "only": True}),
    Case("placed", view="check", args={"phase": "placed", "severity": "warn"}),
    Case("routed", view="drc", args={"severity": "error"}),
    Case("routed", view="check"),
    Case(
        "routed",
        view="check",
        args={"phase": "routed", "fresh": True, "rule": "unrouted"},
    ),
    Case("routed", view="route-status"),
    Case("routed", view="congestion"),
    Case("routed", view="raw", args={"meta_key": "last_route"}),
    Case("routed", view="log"),
    Case("routed", view="svg", args={"level": "board", "layers": ["B.Cu"]}),
    Case("routed", view="svg", args={"level": "sketch"}),
    Case("routed", view="svg", args={"level": "fab", "refdes": ["U1"], "margin": 2}),
    Case("routed", view="gerber", args={"allow_synthesized": True}),
    Case("routed", view="fab"),
    Case("routed", view="epro", args={"verify": True}),
    # Each inspection below asks twice with equivalent selectors.
    Case("routed", "@SIG", "wire"),
    Case("routed", view="wire", args={"net": "SIG"}),
    Case("routed", "#U1.SIG", "wire"),
    Case("routed", view="wire", args={"pin": "U1.SIG"}),
    Case("routed", "#U1", "part"),
    Case("routed", view="part", args={"refdes": "U1"}),
    Case("routed", "@SIG", "layer", {"layer": "B.Cu"}),
    Case("routed", view="layer", args={"layer": "B.Cu", "net": "SIG"}),
    Case("routed", "#U1", "snippet", {"margin": 1}),
    Case("routed", view="snippet", args={"refdes": "U1", "margin": 1}),
    Case("placed", view="easyeda"),
    Case("placed", view="easyeda-pro"),
    Case("placed", view="epro2"),
    Case("generated", view="capability"),
    Case("generated", view="capability", args={"name": "ARR1", "format": "ledger"}),
    Case("generated", view="measures"),
    Case("crossed", view="crossings"),
    Case("crossed", view="feasibility"),
    Case("crossed", view="topo"),
    Case("crossed", view="topo", args={"run": "latest", "part": "pairs"}),
    Case("channels", view="channel-map", args={"format": "json"}),
    Case("channels", view="route-status"),
    Case("script", view="frames"),
    Case("script", view="frames", args={"refdes": "U1"}),
    # Six invalid calls. "-missing" extends the slug just like any other
    # id suffix, so the manifest records the unknown-design call literally.
    Case("placed", view="netlst"),
    Case("placed", "#MISSING"),
    Case("placed", "@MISSING"),
    Case("placed", view="proximity"),
    Case("placed", view="pinout"),
    Case("placed", "-missing"),
]


# History belongs to the document store. The database recorder leaves
# these calls out; their answers follow the actual MemoryHost changes.
HISTORY_CASES = [
    Case("placed", view="history"),
    Case("placed", view="history", args={"limit": 1}),
]


def answer(handler: PcbHandler, slug: str, case: Case) -> str:
    try:
        response = handler.get(id=slug + case.id, view=case.view, args=case.args)
    except PrecisError as exc:
        lines = [f"REFUSED {type(exc).__name__}: {exc.cause}"]
        nexts = [exc.next] if isinstance(exc.next, str) else exc.next or []
        lines.extend(f"next: {hint}" for hint in nexts)
        if exc.options:
            lines.append("options: " + ", ".join(exc.options))
        return "\n".join(lines)
    # interpreted() already puts the handler's alias reading in the body.
    return response.body


def dump(store: Store, out: Path) -> None:
    for name, build in DESIGNS.items():
        handler = PcbHandler(hub=Hub(store=store))
        slug = build(handler)
        ref = store.get_ref(kind="pcb", id=slug)
        assert ref is not None
        root = out / name
        export_design(store, DirectoryStore(root / "documents", create=True), slug)
        views = root / "views"
        views.mkdir(exist_ok=True)
        cases = []
        for case in CASES:
            if case.design == name:
                (views / (case.name + ".txt")).write_bytes(
                    answer(handler, slug, case).encode("utf-8")
                )
                cases.append(
                    {
                        "name": case.name,
                        "id": case.id,
                        "view": case.view,
                        "args": case.args,
                    }
                )
        parts = {
            str(i["part_lcsc"]).strip().upper()
            for i in store.pcb_load(ref.id)["instances"]
            if i.get("part_lcsc")
        }
        meta = {
            "slug": slug,
            "ref_id": ref.id,
            "cases": cases,
            "catalog": {
                "footprints": {
                    part: store.part_footprint_get(part) for part in sorted(parts)
                },
                "availability": store.pcb_bom_availability(ref.id),
            },
        }
        (root / "meta.json").write_text(
            json.dumps(_plain(meta), sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )


LIVE_ONLY: dict[str, str] = {
    "001-default": "tags_for reads the design's tags.",
    "042-default": "tags_for reads the design's tags.",
    "005-bom": "The datasheet status and BOM footer use part records and component_role_categories.",
    "046-bom": "The BOM footer reads component_role_categories.",
    "083-bom": "The BOM footer reads component_role_categories.",
    **dict.fromkeys(
        (
            "010-gerber",
            "016-drc",
            "017-check",
            "039-part",
            "041-snippet",
            "051-gerber",
            "093-check",
            "096-check",
            "104-gerber",
        ),
        "The inline check reads pin assignments from job records with recent_refs.",
    ),
    **dict.fromkeys(
        ("026-raw", "067-raw"), "The raw view reads the thing's tags and links."
    ),
    "099-raw": "The raw view calls tags_for even for a single metadata key.",
    **dict.fromkeys(
        ("027-links", "068-links", "091-links"),
        "The links view reads edges and their endpoint records.",
    ),
    **dict.fromkeys(
        ("090-topo", "125-topo", "126-topo"),
        "recent_refs reads the design's topo jobs.",
    ),
    "103-svg": "The fab overlay reads wires and masks from the latest topo job.",
}
OPEN: dict[str, str] = {}

_CLOCK = "the document store keeps the times of a design by its own clock"
DIFFERS: dict[str, tuple[str, str]] = {
    "026-raw": (r"^(created_at|updated_at): ", _CLOCK),
    # The lines of the printed meta: a brace alone or an indented line.
    "067-raw": (
        r"^(created_at|updated_at): |^(\{\}?|\}|  .*)$",
        _CLOCK + "; the stackup is part of board.json and shows as the "
        "record's meta, where the database kept it in the board's row",
    ),
}


def documents_host(directory: Path, *, records=None, folder="documents") -> MemoryHost:
    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    host = MemoryHost(first_number=meta["ref_id"])
    root = directory / folder
    design = root / meta["slug"]
    changes = []
    for folder, dirs, filenames in os.walk(design):
        if "archive" in dirs:
            dirs.remove("archive")
        for filename in filenames:
            path = Path(folder) / filename
            raw = path.read_bytes()
            content = json.loads(raw) if path.suffix == ".json" else raw
            changes.append(
                Write(path.relative_to(root).as_posix(), content, expect=None)
            )
    host.documents().apply(changes)
    for row in meta["catalog"]["availability"]:
        number = row["part_lcsc"]
        if number:
            host.catalog.parts[number] = {
                k: v
                for k, v in row.items()
                if k
                not in {"component_id", "label", "part_lcsc", "refdes", "qty", "supply"}
            }
            if (
                records is not None
                and (part_id := records.part_ref_id(number)) is not None
            ):
                host.catalog.records[number] = part_id
    host.catalog.footprints.update(
        {k: v for k, v in meta["catalog"]["footprints"].items() if v is not None}
    )
    return host
