"""How ``examples/designs/blinky`` was made, and how to make it again.

The design is the board script ``examples/boards/blinky_led/main.py`` as
design files (``docs/design-files.md``), routed and checked offline:

1. the script gives the board, placement and script members of ``design.json``;
2. the design is read back from its files, and what they say is routed as
   placed (``precis_pcb.local.route``), adding the routes member;
3. the routed board is checked (``precis_pcb.local.drc``):
   ``checks/0001.json``;
4. a question and its answer go to ``notes.jsonl``, one line per step to
   ``log.jsonl``.

Nothing here needs a database or a network.
``tests/test_pcb_design_files.py`` runs it and compares the result with the
committed files.

    python examples/designs/make.py [ROOT]     # default: this directory
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
from pathlib import Path

from mcp_dispatch_store import ANY, DirectoryStore, MemoryStore, copy_documents

from precis_pcb import local
from precis_pcb.design_files import (
    content_hash,
    design_from_script,
    load_design,
    write_design,
)

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "boards" / "blinky_led" / "main.py"
SLUG = "blinky"
#: The example is the same each time it is made: every time in it is this one.
AT = "2026-12-05T12:00:00+00:00"


def make(root: Path) -> str:
    """Write the design ``blinky`` under ``root``; returns its revision."""
    store = MemoryStore()

    # 1. The authored documents, from the board script.
    design = design_from_script(
        SCRIPT, slug=SLUG, title="Blinky: a resistor and an LED"
    )
    revision = design.revision()
    write_design(store, design, expect=ANY, op="from-script", at=AT)

    # 2. Route what the files say, with every part where placement
    #    puts it. Routing does not change the revision: the routes name it.
    design = load_design(store, SLUG)
    with tempfile.TemporaryDirectory() as scratch:
        routed = local.route(design.batch(), place=False, out=scratch)
    copper = local.copper_json(routed)
    design.routes = {
        "for": revision,
        "routes": copper["routes"],
        "copper": copper["copper"],
        "planes": [],
        "last_route": {"digest": copper["digest"]},
    }
    write_design(store, design, expect=revision, op="route", at=AT)

    # 3. Check the routed board. The check names the revision and the routes
    #    it judged; when either is no longer current, the check is stale.
    design.checks.append(
        {
            "for": revision,
            "routes": content_hash(design.routes_document()),
            "run": "0001",
            "phase": "placed",
            "scope": "full",
            "at": AT,
            "findings": [dataclasses.asdict(f) for f in local.drc(routed)],
        }
    )
    write_design(store, design, expect=revision, op="check", at=AT)

    # 4. A question and its answer, as the design chat leaves them.
    design.notes += [
        {
            "name": "q-open-cathode",
            "kind": "question",
            "body": "Why does D1.2 connect to nothing?",
            "re": None,
            "about": ["D1.2"],
            "origin": "user",
            "at": AT,
        },
        {
            "name": "a-open-cathode",
            "kind": "answer",
            "body": 'On purpose: main.py says d1["2"].nc(). A connector lands there.',
            "re": "q-open-cathode",
            "about": ["D1.2"],
            "origin": "user",
            "at": AT,
        },
    ]

    # Written only if the design is still the one that was routed and checked.
    write_design(store, design, expect=revision, op="note", at=AT)
    stale = load_design(store, SLUG).stale()
    if stale:
        raise SystemExit(f"stale right after it was made: {stale}")
    copy_documents(store, DirectoryStore(root, create=True), expect=ANY)
    return revision


if __name__ == "__main__":
    print(make(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE))
