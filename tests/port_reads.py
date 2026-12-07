"""Cases and expected differences for the recorded design reads."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_dispatch_store import Write

from precis.errors import PrecisError
from precis_pcb import catalog as pcb_catalog
from precis_pcb.handler import PcbHandler
from tests.catalog_rows import write_part
from tests.host_memory import MemoryHost

DESIGNS = {"crossed", "placed", "script", "unplaced", "routed", "channels", "generated"}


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

#: Answers that quote a ZIP's byte count and SHA-256. The members are the
#: same on every platform; the compressed bytes depend on the zlib build
#: (the test image's differs from the one that recorded them).
ZIPPED: dict[str, str] = {
    name: "a ZIP's bytes depend on the zlib build, not on the design"
    for name in (
        "052-fab",
        "073-epro",
        "105-fab",
        "106-epro",
        "117-easyeda",
        "118-easyeda-pro",
        "119-epro2",
    )
}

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
    from tests.port_data import converted

    seed = converted(root, meta["slug"])
    host.documents().apply(
        [
            Write(
                name,
                seed.read_json(name)
                if name.endswith(".json")
                else seed.read_bytes(name),
                expect=None,
            )
            for name in seed.names()
        ]
    )
    for row in meta["catalog"]["availability"]:
        number = row["part_lcsc"]
        if number:
            write_part(
                number,
                {
                    k: v
                    for k, v in row.items()
                    if k
                    not in {
                        "component_id",
                        "label",
                        "part_lcsc",
                        "refdes",
                        "qty",
                        "supply",
                    }
                },
            )
            if (
                records is not None
                and (part_id := records.part_ref_id(number)) is not None
            ):
                host.catalog.records[number] = part_id
    for number, fp in meta["catalog"]["footprints"].items():
        if fp is not None:
            pcb_catalog.put_footprint(host.documents(), number, fp)
    return host
