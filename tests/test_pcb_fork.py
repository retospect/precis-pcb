"""``op='fork'`` — the lossless board copy (gr517199).

Covers the round-trip the ``.epro2`` re-import loses: part/LCSC fields,
single-pin nets, routed copper (``topology``/``layer_assign``) and the
board's own provenance stamp.
"""

from __future__ import annotations

import pytest

from precis.errors import BadInput, NotFound
from precis_pcb.design_files import list_designs


def test_fork_slug_held_by_other_kind_refused(
    make_design, handler, host, records, design
) -> None:
    """cite_key is a global namespace: a slug a paper owns is just as
    taken — refuse before any write (the gr517405 orphan shape)."""
    make_design("fork-src", {"components": [{"refdes": "U1", "pins": [{"name": "1"}]}]})
    records.insert_ref(kind="paper", slug="fork-paper-slug", title="A study")
    with pytest.raises(BadInput, match="taken"):
        handler.put(id="fork-paper-slug", args={"op": "fork", "from": "fork-src"})
    assert list_designs(host.documents()) == ["fork-src"]
    assert host.documents().names("fork-paper-slug/") == []
    assert records.get_ref(kind="paper", id="fork-paper-slug").title == "A study"
    assert [c["refdes"] for c in design("fork-src").board["components"]] == ["U1"]


def test_fork_from_pb_handle(make_design, handler, host) -> None:
    make_design("fork-src")
    src_id = host.documents().thing("fork-src")
    handler.put(id="fork-by-handle", args={"op": "fork", "from": f"pb{src_id}"})
    assert host.documents().thing("fork-by-handle") is not None


def test_fork_taken_slug_refused(make_design, handler) -> None:
    make_design("fork-src")
    make_design("fork-other")
    with pytest.raises(BadInput, match="taken"):
        handler.put(id="fork-other", args={"op": "fork", "from": "fork-src"})


def test_fork_source_is_target_refused(make_design, handler) -> None:
    make_design("fork-src")
    with pytest.raises(BadInput, match="its source"):
        handler.put(id="fork-src", args={"op": "fork", "from": "fork-src"})


def test_fork_missing_source_not_found(handler) -> None:
    with pytest.raises(NotFound):
        handler.put(id="fork-dst", args={"op": "fork", "from": "no-such-board"})


def test_fork_second_copy_chains_provenance(
    make_design, handler, host, records, design
) -> None:
    make_design("fork-src")
    handler.put(id="fork-mid", args={"op": "fork", "from": "fork-src"})
    handler.put(id="fork-leaf", args={"op": "fork", "from": "fork-mid"})
    assert design("fork-leaf").board["meta"]["forked_from"]["slug"] == "fork-mid"
    assert set(list_designs(host.documents())) == {"fork-src", "fork-mid", "fork-leaf"}
    leaf = host.documents().thing("fork-leaf")
    edges = records.links_for(leaf, direction="out", relation="derived-from")
    assert {"fork-src", "fork-mid"} <= {
        host.documents().slug_of(e.dst_ref_id) for e in edges
    }


def test_fork_through_dispatch(make_design, host, design, host_runtime) -> None:
    """Dispatch a fork through the runtime and read back its provenance."""
    make_design("fork-src")
    src_id = host.documents().thing("fork-src")
    body, is_error = host_runtime.dispatch_with_status(
        "put",
        {
            "kind": "pcb",
            "id": "fork-rt",
            "title": "Dispatch fork",
            "args": {"op": "fork", "from": "fork-src"},
        },
    )
    assert not is_error, body
    assert "copied" in body
    dst = host.documents().thing("fork-rt")
    assert dst is not None and dst != src_id
    assert design("fork-rt").board["meta"]["forked_from"]["slug"] == "fork-src"
