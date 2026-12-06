"""Linkable parts (design in the ``precis.handlers.part`` docstring).

A catalog part becomes a lazy ``part`` ref on its first add-mode link:
``Store.ensure_part_ref`` mints it, the two generic link doors call it,
``get(kind='part')`` shows the ref's ring, and a datasheet's
``part_lcsc`` dual-writes a ``datasheet-of`` edge.
"""

from __future__ import annotations

from precis.vendor import catalog


def _catalog_rows(*lcsc: int) -> list[dict]:
    rows = [
        catalog.normalize_jlcparts_row(
            {
                "lcsc": n,
                "manufacturer": "Samsung",
                "mfr_part": f"CL05B{n}",
                "description": "100nF 16V X7R 0402 capacitor",
                "basic": 1,
                "stock": 1000,
                "package": "0402",
            }
        )
        for n in lcsc
    ]
    return [r for r in rows if r]


# ── slice 2: board → part contains edges ─────────────────────────────


def test_an_uncatalogued_board_part_gets_no_edge_and_no_error(
    handler, host, records, seed_parts
):
    seed_parts(_catalog_rows(25804, 1525))
    handler.put(
        id="b2",
        args={
            "components": [
                {"refdes": "R1", "part": "C99999999", "pins": [{"name": "1"}]},
                {"refdes": "R2", "pins": [{"name": "1"}]},
            ]
        },
    )
    assert (
        records.links_for(
            host.documents().thing("b2"), direction="out", relation="contains"
        )
        == []
    )
    assert records.part_ref_id("C99999999") is None


def test_a_regenerated_expansion_moves_and_drops_part_edges(
    handler, host, records, seed_parts, monkeypatch
):
    from precis_pcb.generators import GeneratorExpansion

    def _expand(generator: str, name: str, params: dict) -> GeneratorExpansion:
        lcsc = {1: ["C25804", "C25804"], 2: ["C1525"]}[params["v"]]
        refdes = [name, f"{name}_B"][: len(lcsc)]
        return GeneratorExpansion(
            refdes=name,
            generator="fake_parts_gen",
            version=1,
            canonical_params=dict(params),
            components=[
                {"refdes": r, "part_lcsc": c, "pins": [{"name": "1"}]}
                for r, c in zip(refdes, lcsc, strict=True)
            ],
            nets=[],
            connections=[],
            footprints=[],
            features=[],
            ledger={},
        )

    monkeypatch.setattr("precis_pcb.generators.expand", _expand)

    seed_parts(_catalog_rows(25804, 1525))

    def apply(v: int):
        handler.put(
            id="b3",
            args={
                "generators": [
                    {"name": "G", "generator": "fake_parts_gen", "params": {"v": v}}
                ]
            },
        )

    def edges():
        board = host.documents().thing("b3")
        return {
            records.get_ref(kind="part", id=e.dst_ref_id).slug: e.meta
            for e in records.links_for(board, relation="contains", direction="out")
        }

    apply(1)
    assert edges() == {"C25804": {"refdes": ["G", "G_B"], "qty": 2}}
    apply(2)
    assert edges() == {"C1525": {"refdes": ["G"], "qty": 1}}
