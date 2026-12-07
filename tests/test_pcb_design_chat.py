"""Identity-preserving views and real PostgreSQL transaction races (dev only)."""

from __future__ import annotations

import copy

import pytest

from precis.dispatch import Hub
from precis_pcb import catalog as pcb_catalog
from precis_pcb.web import pcb_design
from tests.catalog_rows import write_part
from tests.host_fixtures import capture_page


def _batch():
    return {
        "components": [
            {
                "refdes": r,
                "label": "resistor",
                "footprint": "local-R",
                "pins": [{"name": "1", "pad": "1"}],
            }
            for r in ("R1", "R2")
        ],
        "nets": [{"name": "SIG"}],
        "connections": [{"net": "SIG", "refdes": "R1", "pin": "1"}],
        "footprints": [
            {
                "name": "local-R",
                "pads": [
                    {
                        "number": "1",
                        "x": 0,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    }
                ],
            }
        ],
    }


def _seed_page(
    handler, page_edit, slug="selection_fixture", *, placed=False, part=None
):
    batch = _batch()
    for component in batch["components"]:
        if placed:
            component.update(x=10 if component["refdes"] == "R1" else 20, y=10, rot=0)
        if part is not None:
            component["part"] = part
    handler.put(id=slug, args=batch)
    page = page_edit(slug)
    view = capture_page(page)
    selected = next(i for i in view.instances if i["refdes"] == "R1")
    return Hub(store=page), view.ref, {**view.context, "selected": [selected]}


def test_view_distinguishes_instances_sharing_a_footprint_and_get_writes_nothing(
    handler, page_edit, design
):
    hub, ref, context = _seed_page(handler, page_edit)
    initial_head = design(ref.slug).stored["log.jsonl"]
    view = capture_page(hub.store)
    assert len({i["instance_id"] for i in view.instances}) == 2
    assert view.instances[0]["footprint"] == view.instances[1]["footprint"]
    assert view.instances[0]["footprint"]["id"] == {"ref_id": ref.id, "name": "local-R"}
    assert pcb_design.resolve_selection(view, context) == context
    assert design(ref.slug).stored["log.jsonl"] == initial_head
    forged = copy.deepcopy(context)
    forged["selected"][0]["footprint"]["id"]["ref_id"] += 1
    with pytest.raises(ValueError, match="forged"):
        pcb_design.resolve_selection(view, forged)


def test_default_renderer_bytes_unchanged_and_manifest_targets_escape_identity(
    handler, page_edit
):
    hub, ref, _ = _seed_page(handler, page_edit, placed=True)
    view = capture_page(hub.store)
    renderer = pcb_design.bound_handler(hub.store)
    plain = renderer._render_fab_svg(ref.id, ref.slug).body
    marked = renderer._render_fab_svg(
        ref.id,
        ref.slug,
        selection_manifest={
            "board_ref_id": ref.id,
            "snapshot": view.token,
            "instances": view.instances,
        },
    ).body
    assert renderer._render_fab_svg(ref.id, ref.slug).body == plain
    assert "data-pcb-instance" not in plain
    assert f'data-pcb-board="{ref.id}"' in marked
    for i in view.instances:
        assert f'data-pcb-instance="{i["instance_id"]}"' in marked
    import xml.etree.ElementTree as ET

    ET.fromstring(marked)


def test_cached_library_uuid_and_volatile_stock_are_separate_from_instance_id(
    handler, page_edit
):

    hub, ref, _ = _seed_page(handler, page_edit, part="C999998")
    uuid = "0123456789abcdef0123456789abcdef"
    documents = handler.host.documents()
    pcb_catalog.put_footprint(
        documents,
        "C999998",
        {
            "source": "easyeda:packageDetail:" + uuid,
            "pads": [
                {"number": "1", "x": 0, "y": 0, "w": 0.6, "h": 0.6, "shape": "rect"}
            ],
        },
    )
    write_part("C999998", {"stock": 100})
    before = capture_page(page_edit(ref.slug))
    assert before.instances[0]["footprint"]["id"] == uuid
    assert before.instances[0]["footprint"]["part_lcsc"] == "C999998"
    write_part("C999998", {"stock": 5})
    after = capture_page(page_edit(ref.slug))
    assert before.token == after.token
