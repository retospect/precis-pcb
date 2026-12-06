"""Board-object handles (via / silk / outline / fiducial) through the note
route and the notes ledger (gr479844 follow-up). Fixture boards only; the
LLM router is stubbed."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests._static import PCB_STATIC
from tests.test_pcb_selection_objects import catalogue, seed


def _object_board(handler, page_edit, slug):
    page = seed(handler, page_edit, slug)
    _, objects = catalogue(page)
    return page, {o["key"]: o for o in objects}


@pytest.mark.parametrize("kind", ["via", "silk", "outline", "fiducial"])
def test_note_accepts_each_object_kind_handle(
    web_client,
    handler,
    page_edit,
    host,
    design,
    kind,
) -> None:
    page, objs = _object_board(handler, page_edit, f"web_obj_{kind}")
    key = next(k for k, o in objs.items() if o["kind"] == kind)
    seen = host.models.requests
    host.models.answers.append(SimpleNamespace(text="Move R1 next to U1.", error=None))
    r = web_client.post(
        f"/pcb/web_obj_{kind}/note",
        json={"text": f"what is {key} for", "handles": [key]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["about"] == [key]
    note = next(
        n for n in design(page.design.slug).notes if n["name"] == r.json()["name"]
    )
    assert note["about"] == [key]
    # The model got the identity dict as the handle's context.
    assert f"- {key} (object): " in seen[0]["prompt"]
    assert repr(objs[key]["key"]) in seen[0]["prompt"]


def test_note_rejects_unknown_object_key(
    web_client,
    handler,
    page_edit,
    host,
    design,
) -> None:
    page, _ = _object_board(handler, page_edit, "web_obj_bad")
    seen = host.models.requests
    bad = "via:99.0000:99.0000"
    r = web_client.post(
        "/pcb/web_obj_bad/note", json={"text": f"{bad} is wrong", "handles": [bad]}
    )
    assert r.status_code == 400
    assert r.json()["unknown"] == [bad]
    assert "via:20.0000:5.0000" in r.json()["valid"]["objects"]
    assert design(page.design.slug).notes == [] and seen == []


def test_object_note_is_not_dangling_while_the_object_exists(
    handler,
    page_edit,
) -> None:
    from precis_pcb.web.routes import _notes_ctx

    page, objs = _object_board(handler, page_edit, "web_obj_read")
    key = next(k for k, o in objs.items() if o["kind"] == "via")
    page.pcb_note_insert(
        page.ref_id,
        name="q-a",
        kind="question",
        body="x",
        about=[key, "via:0.0000:0.0000"],
    )
    page = page_edit("web_obj_read")
    (thread,) = _notes_ctx(page, page.get_ref(kind="pcb", id="web_obj_read"))["threads"]
    assert thread["note"]["dangling"] == {"via:0.0000:0.0000"}


def test_selection_and_argue_scripts_share_the_attach_event() -> None:
    static = PCB_STATIC
    argue_js = (static / "pcb-argue.js").read_text(encoding="utf-8")
    sel_js = (static / "pcb-selection.js").read_text(encoding="utf-8")
    assert "'pcb-selection-attach'" in sel_js and "dispatchEvent" in sel_js
    assert '"pcb-selection-attach"' in argue_js
    assert "__pcbSelectionWired" in argue_js
